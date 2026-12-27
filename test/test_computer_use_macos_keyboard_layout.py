"""A macOS character key is sent on the key that types it on the current layout.

``keymap.KEYCODES`` holds US key positions, so ``cmd+a`` posted as keycode 0 reached
Cmd+Q on a French (AZERTY) layout and ``cmd+z`` reached Cmd+Y on a German (QWERTZ)
one. ``macos_keyboard_layout`` reads the current layout and resolves a character key
through it; a named key keeps its fixed code, and a layout that cannot be read or
does not type the character refuses with nothing sent.

The five injected tables carry what ``UCKeyTranslate`` reported for those
characters on a real Mac (AZERTY, QWERTZ, "Dvorak - QWERTY Command", Russian, US). The
TextInputSources reads run against the fake Carbon of ``computer_use_fake_carbon``
on the fake frameworks of ``test_computer_use_ffi.py``, so the real ctypes paths run
on every platform. The module under test is imported when a test runs rather than
at collection.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import struct
from pathlib import Path
from typing import Any

import pytest
from computer_use_fake_carbon import (
    STATE_COMMAND,
    STATE_PLAIN,
    STATE_SHIFT,
    TID_INPUT_SOURCE,
    US_ID,
    layout_data,
    us_layout,
    us_table,
)
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _stage_window,
    fakes_fixture,
    keys_fixture,
)
from test_computer_use_ffi import _Fakes
from test_computer_use_menu_chords_macos import _active, _posted, _reads, _stage_textedit

from kiro_crew import platform_compat
from kiro_crew.computer_use import keymap, macos_driver
from kiro_crew.computer_use.types import ComputerUseError, KeyParseError

# This file replaces ctypes.CDLL, find_library or a cached libc handle for a test,
# so the shared macOS handle caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_ROOT = Path(__file__).resolve().parents[1]
_CMD = keymap.FLAG_COMMAND
_SHIFT = keymap.FLAG_SHIFT
_CTRL = keymap.FLAG_CONTROL
_FRENCH = "com.apple.keylayout.French"
_GERMAN = "com.apple.keylayout.German"
_DVORAK_CMD = "com.apple.keylayout.DVORAK-QWERTYCMD"
_RUSSIAN = "com.apple.keylayout.Russian"


def _kbl() -> Any:
    """The module under test, imported when a test runs rather than at collection."""
    return importlib.import_module("kiro_crew.computer_use.macos_keyboard_layout")


def _table(source_id: str, typed: dict, with_command: dict) -> Any:
    return _kbl().LayoutTable(source_id=source_id, typed=typed, with_command=with_command)


def _azerty() -> Any:
    typed = {
        "a": (12, False), "q": (0, False), "z": (13, False), "w": (6, False),
        "y": (16, False), "s": (1, False), "c": (8, False), "A": (12, True),
        "Z": (13, True), "1": (18, True), "&": (18, False), "2": (19, True),
        "@": (10, False), "?": (46, True), "/": (47, True), "-": (24, False),
        "=": (44, False), "é": (19, False),
    }  # fmt: skip
    with_command = {
        "a": 12, "q": 0, "z": 13, "w": 6, "y": 16, "s": 1, "c": 8, "&": 18,
        "@": 10, "-": 24, "=": 44, "é": 19,
    }  # fmt: skip
    return _table(_FRENCH, typed, with_command)


def _qwertz() -> Any:
    typed = {
        "a": (0, False), "q": (12, False), "z": (16, False), "w": (13, False),
        "y": (6, False), "s": (1, False), "c": (8, False), "A": (0, True),
        "Z": (16, True), "1": (18, False), "&": (22, True), "2": (19, False),
        "?": (27, True), "/": (26, True), "-": (44, False), "=": (29, True),
        '"': (19, True),
    }  # fmt: skip
    with_command = {
        "a": 0, "q": 12, "z": 16, "w": 13, "y": 6, "s": 1, "c": 8, "1": 18, "2": 19, "-": 44,
    }  # fmt: skip
    return _table(_GERMAN, typed, with_command)


def _dvorak_qwerty_command() -> Any:
    typed = {
        "a": (0, False), "q": (7, False), "z": (44, False), "w": (43, False),
        "y": (17, False), "s": (41, False), "c": (34, False), "A": (0, True),
        "Z": (44, True), "1": (18, False), "2": (19, False), "@": (19, True),
        "?": (33, True), "/": (33, False), "-": (39, False), "[": (27, False),
    }  # fmt: skip
    with_command = {
        "a": 0, "q": 12, "z": 6, "w": 13, "y": 16, "s": 1, "c": 8, "1": 18, "2": 19,
        "/": 44, "-": 27, "[": 33,
    }  # fmt: skip
    return _table(_DVORAK_CMD, typed, with_command)


def _russian() -> Any:
    """Cyrillic plain and Shift answers, the Latin letters only with Command held."""
    typed = {
        "ф": (0, False), "я": (6, False), "с": (8, False), "й": (12, False),
        "Ф": (0, True), "Я": (6, True), "С": (8, True), "1": (18, False),
        "/": (44, False), "?": (44, True),
    }  # fmt: skip
    with_command = {"a": 0, "z": 6, "c": 8, "q": 12, "1": 18, "/": 44}
    return _table(_RUSSIAN, typed, with_command)


_LAYOUTS = {
    "azerty": _azerty,
    "qwertz": _qwertz,
    "dvorak-qwerty-command": _dvorak_qwerty_command,
    "russian": _russian,
    "us": us_table,
}


def _parse(spec: str, layout: str) -> "tuple[int, int]":
    return _kbl().parse_key(spec, _LAYOUTS[layout]())


# ── a character key goes on the key that types it ──


class TestACharacterKey:
    @pytest.mark.parametrize(
        ("layout", "a", "z", "q"),
        [
            ("azerty", 12, 13, 0),
            ("qwertz", 0, 16, 12),
            ("dvorak-qwerty-command", 0, 6, 12),
            ("us", 0, 6, 12),
        ],
    )
    def test_a_cmd_shortcut_is_the_key_that_types_its_letter(self, layout, a, z, q) -> None:
        assert _parse("cmd+a", layout) == (a, _CMD)
        assert _parse("cmd+z", layout) == (z, _CMD)
        assert _parse("cmd+q", layout) == (q, _CMD)

    def test_cmd_a_on_azerty_is_not_the_us_key_that_types_q(self) -> None:
        assert _parse("cmd+a", "azerty") != keymap.parse_key("cmd+a")
        assert _parse("cmd+q", "azerty") == keymap.parse_key("cmd+a")

    def test_a_plain_key_is_the_key_that_types_it_with_nothing_held(self) -> None:
        assert _parse("s", "dvorak-qwerty-command") == (41, 0)
        assert _parse("a", "azerty") == (12, 0)

    def test_command_takes_what_the_keys_type_with_command(self) -> None:
        assert _parse("cmd+s", "dvorak-qwerty-command") == (1, _CMD)

    def test_control_takes_what_the_keys_type_with_command_too(self) -> None:
        # Read from the installed layout's data, UCKeyTranslate with Control held types
        # U+0003 on keycode 8, the QWERTY C key, and U+0009 on keycode 34, the Dvorak one.
        assert _parse("ctrl+c", "dvorak-qwerty-command") == (8, _CTRL)
        assert _parse("ctrl+c", "russian") == (8, _CTRL)

    def test_option_takes_what_the_keys_type_plainly(self) -> None:
        assert _parse("option+s", "dvorak-qwerty-command") == (41, keymap.FLAG_ALTERNATE)

    def test_a_shortcut_falls_back_to_what_the_keys_type_plainly(self) -> None:
        assert _parse("cmd+?", "us") == (44, _CMD | _SHIFT)
        assert _parse("cmd+1", "azerty") == (18, _CMD | _SHIFT)

    def test_a_glyph_holds_shift_only_when_the_layout_needs_it(self) -> None:
        assert _parse("@", "azerty") == (10, 0)
        assert _parse("cmd+@", "azerty") == (10, _CMD)
        assert _parse("@", "us") == (19, _SHIFT)
        assert _parse("shift+@", "azerty") == (10, 0)

    def test_a_written_shift_stays(self) -> None:
        assert _parse("shift+2", "azerty") == (19, _SHIFT)
        assert _parse("cmd+shift+z", "qwertz") == (16, _CMD | _SHIFT)

    @pytest.mark.parametrize("layout", sorted(_LAYOUTS))
    def test_a_capital_in_a_chord_is_shift_and_its_letters_command_key(self, layout) -> None:
        letters = [char for char in _LAYOUTS[layout]().with_command if "a" <= char <= "z"]
        assert letters
        for letter in letters:
            for held in ("cmd", "ctrl", "cmd+option"):
                capital = _parse(f"{held}+{letter.upper()}", layout)
                assert capital == _parse(f"{held}+shift+{letter}", layout), (held, letter)

    def test_cmd_capital_z_is_not_the_key_that_types_a_capital_z_plainly(self) -> None:
        assert _parse("cmd+Z", "dvorak-qwerty-command") == (6, _CMD | _SHIFT)
        assert _parse("Z", "dvorak-qwerty-command") == (44, _SHIFT)
        assert _parse("cmd+Z", "russian") == (6, _CMD | _SHIFT)

    def test_a_capital_typed_plainly_is_what_the_layout_types_with_shift(self) -> None:
        assert _parse("Z", "azerty") == _parse("shift+z", "azerty") == (13, _SHIFT)
        with pytest.raises(ComputerUseError):
            _parse("Z", "russian")

    def test_a_capital_menu_shortcut_and_its_chord_compare_equal(self) -> None:
        menus = importlib.import_module("kiro_crew.computer_use.menu_bar_macos")
        for layout in ("dvorak-qwerty-command", "russian"):
            table = _LAYOUTS[layout]()
            item = menus.item_chord("Z", menus.MENU_MODIFIER_SHIFT, table)
            assert item == _kbl().parse_key("cmd+Z", table), layout

    def test_a_key_name_is_its_character(self) -> None:
        assert _parse("cmd+minus", "azerty") == (24, _CMD)
        assert _parse("slash", "qwertz") == (26, _SHIFT)


class TestANamedKey:
    @pytest.mark.parametrize(
        "spec", ["return", "escape", "cmd+left", "f5", "keypad1", "cmd+space", "ctrl+tab", "delete"]
    )
    @pytest.mark.parametrize("layout", [*sorted(_LAYOUTS), None])
    def test_keeps_its_code_on_every_layout(self, spec, layout) -> None:
        table = None if layout is None else _LAYOUTS[layout]()
        assert _kbl().parse_key(spec, table) == keymap.parse_key(spec)

    def test_reads_no_layout(self, monkeypatch) -> None:
        reads = []
        monkeypatch.setattr(_kbl(), "current_table", lambda: reads.append(1))
        assert _kbl().table_for("cmd+left") is None
        assert reads == []
        _kbl().table_for("cmd+a")
        assert reads == [1]


class TestItRefuses:
    @pytest.mark.parametrize("spec", ["cmd+a", "ctrl+c", "a", "@", "slash"])
    def test_a_character_key_when_the_layout_cannot_be_read(self, spec) -> None:
        with pytest.raises(ComputerUseError) as raised:
            _kbl().parse_key(spec, None)
        text = str(raised.value)
        assert text.startswith("the current keyboard layout could not be read")
        assert f"nothing was sent for {spec}" in text
        assert "computer_type_text" in text

    @pytest.mark.parametrize(
        ("spec", "layout", "char"),
        [("cmd+[", "qwertz", "["), ("@", "qwertz", "@"), ("cmd+]", "azerty", "]")],
    )
    def test_a_character_no_key_of_the_layout_types(self, spec, layout, char) -> None:
        with pytest.raises(ComputerUseError) as raised:
            _parse(spec, layout)
        text = str(raised.value)
        source_id = _LAYOUTS[layout]().source_id
        assert text.startswith(
            f"no key of the current keyboard layout ({source_id}) types '{char}' with or "
            "without Shift"
        )
        assert f"nothing was sent for {spec}" in text

    def test_an_unknown_key_is_still_a_parse_error(self) -> None:
        with pytest.raises(KeyParseError):
            _kbl().parse_key("cmd+nosuchkey", None)


# ── the table, built from UCKeyTranslate ──


def _translator(chars: dict, *, units: int = 1, status: int = 0):
    """A ``UCKeyTranslate`` answering ``chars[(keycode, state)]``."""

    def translate(layout, keycode, action, state, kbd, options, dead, size, length, out):
        char = chars.get((keycode, state))
        if char is None:
            length._obj.value = 0
            return status
        for index, unit in enumerate(char):
            out[index] = ord(unit)
        length._obj.value = units
        return status

    return translate


def _build(chars: dict, **kwargs) -> Any:
    return _kbl()._build(layout_data("x"), 40, "x", _translator(chars, **kwargs))


class TestTheTable:
    def test_an_unshifted_key_wins_over_a_shifted_one(self) -> None:
        table = _build({(0, STATE_SHIFT): "x", (5, STATE_PLAIN): "x"})
        assert table.typed["x"] == (5, False)

    def test_the_first_key_wins(self) -> None:
        table = _build({(3, STATE_PLAIN): "x", (7, STATE_PLAIN): "x"})
        assert table.typed["x"] == (3, False)

    def test_command_answers_are_read_with_command_and_without_shift(self) -> None:
        chars = {
            (1, STATE_PLAIN): "o",
            (1, STATE_COMMAND): "s",
            (2, STATE_COMMAND | STATE_SHIFT): "t",
        }
        table = _build(chars)
        assert table.with_command == {"s": 1}
        assert table.typed == {"o": (1, False)}

    def test_only_one_printable_character_is_kept(self) -> None:
        chars = {(0, STATE_PLAIN): "\x01", (1, STATE_PLAIN): " ", (2, STATE_PLAIN): " "}
        assert _build({**chars, (3, STATE_PLAIN): "k"}).typed == {"k": (3, False)}
        assert _build({(3, STATE_PLAIN): "k"}, units=2) is None

    def test_a_failed_translation_is_skipped(self) -> None:
        assert _build({(3, STATE_PLAIN): "k"}, status=-50) is None

    def test_only_character_keys_are_read(self) -> None:
        chars = {(code, STATE_PLAIN): chr(0x4E00 + code) for code in range(128)}
        table = _build(chars)
        assert sorted(code for code, _shift in table.typed.values()) == list(
            _kbl().CHARACTER_KEYCODES
        )
        assert 36 not in _kbl().CHARACTER_KEYCODES and 49 not in _kbl().CHARACTER_KEYCODES

    def test_the_us_fake_builds_the_us_table(self) -> None:
        table = _kbl()._build(layout_data(US_ID), 40, US_ID, _translator(us_layout()))
        assert dict(table.typed) == dict(us_table().typed)
        assert dict(table.with_command) == dict(us_table().with_command)


def _header(fmt: int = 0x1002, count: int = 1, feature: int = 0) -> bytes:
    return struct.pack("<HHII", fmt, 0, feature, count)


def _entry(*offsets: int) -> bytes:
    return struct.pack("<7I", 0, 0, *offsets)


class TestTheLayoutData:
    def test_a_header_with_its_offsets_inside_is_valid(self) -> None:
        assert _kbl().valid_layout_data(layout_data("x"))

    @pytest.mark.parametrize(
        "data",
        [
            b"",
            _header()[:8],
            _header(fmt=0x1001) + _entry(40, 40, 0, 0, 0) + b"tail",
            _header(count=0) + _entry(40, 40, 0, 0, 0) + b"tail",
            _header(count=65) + _entry(40, 40, 0, 0, 0) * 65 + b"tail",
            _header(count=2) + _entry(40, 40, 0, 0, 0) + b"tail",
            _header(feature=999) + _entry(40, 40, 0, 0, 0) + b"tail",
            _header() + _entry(0, 40, 0, 0, 0) + b"tail",
            _header() + _entry(40, 0, 0, 0, 0) + b"tail",
            _header() + _entry(999, 40, 0, 0, 0) + b"tail",
            _header() + _entry(40, 999, 0, 0, 0) + b"tail",
            _header() + _entry(40, 40, 999, 0, 0) + b"tail",
            _header() + _entry(40, 40, 0, 0, 999) + b"tail",
        ],
        ids=[
            "empty", "short", "format", "no-types", "too-many-types", "types-past-end",
            "features-past-end", "no-modifiers", "no-characters", "modifiers-past-end",
            "characters-past-end", "states-past-end", "sequences-past-end",
        ],
    )  # fmt: skip
    def test_anything_else_is_not(self, data: bytes) -> None:
        assert not _kbl().valid_layout_data(data)

    def test_more_than_the_byte_limit_is_not(self, monkeypatch) -> None:
        monkeypatch.setattr(_kbl(), "UCHR_MAX_BYTES", len(layout_data("x")) - 1)
        assert not _kbl().valid_layout_data(layout_data("x"))

    def test_invalid_data_builds_nothing(self) -> None:
        assert _kbl()._build(b"\x00" * 64, 40, "x", _translator(us_layout())) is None


# ── reading the current layout ──


def _add(fakes: _Fakes, source_id: str, chars: "dict | None" = None, **kwargs) -> None:
    fakes.carbon.add_layout(source_id, us_layout() if chars is None else chars, **kwargs)


class TestTheCurrentLayout:
    def test_the_us_fake_reads_as_the_us_table(self, fakes: _Fakes) -> None:
        table = _kbl().current_table()
        assert table.source_id == US_ID
        assert dict(table.typed) == dict(us_table().typed)

    def test_every_source_it_copies_is_released(self, fakes: _Fakes) -> None:
        _add(fakes, "x.im", data=b"")
        fakes.carbon.current = "x.im"
        assert _kbl().current_table().source_id == US_ID
        sources = [h for h in fakes.heap.created if fakes.heap.type_of(h) == TID_INPUT_SOURCE]
        assert len(sources) == 2
        assert all(handle in fakes.heap.released for handle in sources)
        assert fakes.heap.live == []

    def test_layout_data_over_the_byte_limit_is_never_copied(
        self, fakes: _Fakes, monkeypatch
    ) -> None:
        monkeypatch.setattr(_kbl(), "UCHR_MAX_BYTES", len(layout_data(US_ID)) - 1)
        copied: list = []
        read = fakes.cf.CFDataGetBytePtr

        def byte_ptr(ref):
            copied.append(ref)
            return read(ref)

        fakes.cf.CFDataGetBytePtr = byte_ptr
        assert _kbl().current_table() is None
        assert copied == []

    def test_a_layout_is_read_once_per_source(self, fakes: _Fakes) -> None:
        _add(fakes, _FRENCH)
        _kbl().current_table()
        built = fakes.carbon.calls.count("UCKeyTranslate")
        assert built > 0
        _kbl().current_table()
        assert fakes.carbon.calls.count("UCKeyTranslate") == built
        fakes.carbon.current = _FRENCH
        assert _kbl().current_table().source_id == _FRENCH
        assert fakes.carbon.calls.count("UCKeyTranslate") == 2 * built
        fakes.carbon.current = US_ID
        assert _kbl().current_table().source_id == US_ID
        assert fakes.carbon.calls.count("UCKeyTranslate") == 2 * built

    def test_the_cache_is_bounded(self, fakes: _Fakes) -> None:
        for index in range(_kbl().TABLE_CACHE_LIMIT + 3):
            _add(fakes, f"x.{index}")
            fakes.carbon.current = f"x.{index}"
            assert _kbl().current_table().source_id == f"x.{index}"
            assert len(_kbl()._tables) <= _kbl().TABLE_CACHE_LIMIT

    @pytest.mark.parametrize("data", [b"", b"\x00" * 64], ids=["no-data", "invalid-data"])
    def test_an_input_method_falls_back_to_the_ascii_capable_layout(self, fakes, data) -> None:
        _add(fakes, "x.im", data=data)
        fakes.carbon.current = "x.im"
        assert _kbl().current_table().source_id == US_ID
        assert fakes.carbon.calls[:2] == ["current", "ascii_capable"]

    def test_no_readable_source_is_none(self, fakes: _Fakes) -> None:
        fakes.carbon.current = None
        fakes.carbon.ascii_capable = None
        assert _kbl().current_table() is None

    def test_a_missing_symbol_is_none(self, fakes: _Fakes) -> None:
        del fakes.carbon.UCKeyTranslate
        assert _kbl().current_table() is None

    def test_off_macos_it_is_none(self, fakes: _Fakes, monkeypatch) -> None:
        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        assert _kbl().current_table() is None
        assert fakes.carbon.calls == []

    def test_a_failing_read_is_none(self, fakes: _Fakes, monkeypatch) -> None:
        def boom():
            raise RuntimeError("tis")

        monkeypatch.setattr(fakes.carbon.TISCopyCurrentKeyboardLayoutInputSource, "_fn", boom)
        assert _kbl().current_table() is None

    def test_every_read_holds_the_lock(self, fakes: _Fakes, monkeypatch) -> None:
        held = []
        copy = fakes.carbon._copy
        translate = fakes.carbon._translate

        def copying(which):
            held.append(_kbl()._lock.locked())
            return copy(which)

        def translating(*args):
            held.append(_kbl()._lock.locked())
            return translate(*args)

        monkeypatch.setattr(fakes.carbon, "_copy", copying)
        monkeypatch.setattr(fakes.carbon.UCKeyTranslate, "_fn", translating)
        assert _kbl().current_table() is not None
        assert _kbl().table_from_layout_data(layout_data(US_ID), 40, US_ID) is not None
        assert held and all(held)
        assert not _kbl()._lock.locked()

    def test_reset_binds_again(self, fakes: _Fakes) -> None:
        _kbl().current_table()
        assert _kbl()._carbon is not None and _kbl()._tables
        _kbl().reset()
        assert _kbl()._carbon is None and not _kbl()._tables

    def test_another_layouts_data_is_read_without_selecting_it(self, fakes: _Fakes) -> None:
        _add(fakes, _FRENCH)
        table = _kbl().table_from_layout_data(layout_data(_FRENCH), 40, _FRENCH)
        assert table.source_id == _FRENCH
        assert "current" not in fakes.carbon.calls
        assert _kbl().table_from_layout_data(b"junk", 40, _FRENCH) is None


# ── through the driver ──


def _azerty_chars() -> dict:
    """The fake AZERTY: the US fake with its A/Q and Z/W keys swapped."""
    swap = {0: 12, 12: 0, 6: 13, 13: 6}
    return {(swap.get(code, code), state): char for (code, state), char in us_layout().items()}


def _keys_sent(fakes: _Fakes) -> list:
    downs = [args for args in fakes.calls_named(fakes.cg, "CGEventCreateKeyboardEvent") if args[2]]
    return [keycode for _src, keycode, _down, _handle in downs]


@pytest.mark.usefixtures("keys")
class TestThroughTheDriver:
    def test_cmd_a_goes_on_the_azerty_a_key(self, fakes: _Fakes) -> None:
        _add(fakes, _FRENCH, _azerty_chars())
        fakes.carbon.current = _FRENCH
        _active(fakes, True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert result.ok is True and result.text == "sent cmd+a"
        assert _keys_sent(fakes) == [12]

    def test_a_us_layout_sends_what_it_sent_before(self, fakes: _Fakes) -> None:
        _active(fakes, True)
        for spec in ("cmd+a", "cmd+shift+/", "s", "return"):
            assert macos_driver.MacOSBackend().press_key(_APP, None, spec).ok is True
        assert _keys_sent(fakes) == [
            keymap.parse_key(s)[0] for s in ("cmd+a", "cmd+/", "s", "return")
        ]

    def test_a_character_the_layout_lacks_sends_nothing(self, fakes: _Fakes) -> None:
        chars = {key: char for key, char in us_layout().items() if char != "["}
        _add(fakes, _GERMAN, chars)
        fakes.carbon.current = _GERMAN
        _active(fakes, True)
        result = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+[")
        assert result.ok is False
        assert result.text.startswith(f"no key of the current keyboard layout ({_GERMAN})")
        assert _posted(fakes) == []
        assert _reads(fakes, "AXFrontmost") == []

    def test_an_unreadable_layout_refuses_a_character_key_only(self, fakes: _Fakes) -> None:
        fakes.carbon.current = None
        fakes.carbon.ascii_capable = None
        _active(fakes, True)
        refused = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert refused.ok is False
        assert refused.text.startswith("the current keyboard layout could not be read")
        assert _posted(fakes) == []
        assert macos_driver.MacOSBackend().press_key(_APP, None, "return").ok is True
        assert _keys_sent(fakes) == [keymap.KEYCODES["return"]]

    def test_the_menu_is_read_through_the_same_layout(self, fakes: _Fakes) -> None:
        _add(fakes, _FRENCH, _azerty_chars())
        fakes.carbon.current = _FRENCH
        _stage_textedit(fakes)
        _stage_window(fakes)
        _active(fakes, False)
        select_all = macos_driver.MacOSBackend().press_key(_APP, None, "cmd+a")
        assert select_all.ok is False
        assert '"Edit > Select All"' in select_all.text
        assert _posted(fakes) == []

    def test_a_space_shortcut_keeps_its_key(self) -> None:
        menus = importlib.import_module("kiro_crew.computer_use.menu_bar_macos")
        assert menus.item_chord(" ", 0, None) == keymap.parse_key("cmd+space")
        assert menus.item_chord("a", 0, None) is None


# ── the binding discipline and what each reader is told ──


def test_every_carbon_row_declares_argtypes_and_restype() -> None:
    for symbol, restype, argtypes in _kbl().CARBON_FN_SPECS:
        assert isinstance(argtypes, list), symbol
        assert restype is not None, symbol


def test_secure_entry_is_one_flag_and_unreadable_is_no_answer(fakes: _Fakes, monkeypatch) -> None:
    assert _kbl().secure_entry() is False
    fakes.carbon.secure_entry = 1
    assert _kbl().secure_entry() is True
    monkeypatch.setattr(_kbl(), "_bind_carbon", lambda: None)
    with pytest.raises(ComputerUseError):
        _kbl().secure_entry()


def test_no_library_is_loaded_at_import() -> None:
    tree = ast.parse(inspect.getsource(_kbl()))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute):
                assert call.func.attr not in {"CDLL", "find_library", "in_dll"}


def _flat(path: str) -> str:
    return " ".join((_ROOT / path).read_text(encoding="utf-8").replace("**", "").split())


def test_every_reader_is_told() -> None:
    spec = _flat("docs/system-specs/modules/computer-use.md")
    assert "A macOS key code names a key position, not a character" in spec
    assert "| `computer_use/macos_keyboard_layout.py` |" in spec
    assert "| A macOS character key the current keyboard layout does not type |" in spec
    guide = _flat("src/kiro_crew/docs/computer-use.md")
    assert "a shortcut such as Cmd+A is pressed as your current keyboard layout types it" in guide
    refusals = _flat("src/kiro_crew/builtin_skills/computer-use/references/refusals.md")
    assert "no key of the current keyboard layout" in refusals
    assert "the current keyboard layout could not be read" in refusals
