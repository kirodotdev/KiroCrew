"""The macOS screen-lock read and the empty-window message that uses it.

While the Mac's screen is locked, macOS shows no app's windows to an accessibility
client, so a read of any app finds none. ``macos_ffi.session_screen_locked`` reads the
lock from the session dictionary on every call, ``session_macos.screen_locked`` turns
anything but a definite yes into "unlocked", and ``snapshot_macos.build_snapshot`` asks
it only when the window read came back empty. Runs on every platform over the fake
frameworks shared with ``test_computer_use_ffi``.

``session_macos`` is resolved per test (its fixture) and the message tests look for the
lock's words as text, so a tree without the module fails each test on its own and the
message tests still read the message.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import macos_ffi, snapshot_macos
from kiro_crew.computer_use.types import ComputerUseError

# The fakes replace ctypes.CDLL and find_library for a test, so the shared macOS handle
# caches are put back after each one (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_LOCK_KEY = "CGSSessionScreenIsLocked"
#: The words of ``session_macos.SCREEN_LOCKED_TEXT`` that name the lock.
_LOCKED = "the Mac's screen is locked"


@pytest.fixture(name="session_macos")
def session_macos_fixture() -> Any:
    """The module that answers whether the screen is locked."""
    return importlib.import_module("kiro_crew.computer_use.session_macos")


@pytest.fixture(name="session")
def session_fixture(fakes: _Fakes) -> Callable[..., "list[int]"]:
    """Give the fake CoreGraphics a session dictionary; returns the dictionaries handed out.

    ``session(value=...)`` stages the lock key's value (a fake CF handle), ``session()``
    a dictionary without the key, and ``session(null=True)`` a NULL answer, the one a
    caller outside the window server gets.
    """
    handed: list[int] = []

    def stage(*, value: "int | None" = None, null: bool = False) -> "list[int]":
        def copy() -> int:
            if null:
                return 0
            handle = fakes.new_dict({} if value is None else {_LOCK_KEY: value})
            handed.append(handle)
            return handle

        fakes.cg.CGSessionCopyCurrentDictionary = _FakeFn(copy)
        macos_ffi.reset_frameworks()
        return handed

    return stage


class TestTheLockRead:
    @pytest.mark.parametrize(
        ("make", "locked"),
        [
            pytest.param(lambda f: f.new_bool(True), True, id="boolean-true"),
            pytest.param(lambda f: f.new_bool(False), False, id="boolean-false"),
            pytest.param(lambda f: f.new_number(1), True, id="number-one"),
            pytest.param(lambda f: f.new_number(0), False, id="number-zero"),
            pytest.param(lambda f: f.new_string("yes"), None, id="another-type"),
        ],
    )
    def test_each_stored_shape_reads_as_itself(
        self, fakes: _Fakes, session: Any, make: Any, locked: "bool | None"
    ) -> None:
        handed = session(value=make(fakes))
        assert macos_ffi.session_screen_locked() is locked
        # The dictionary is a Create-Rule copy: released once it has been read.
        assert handed and set(handed) <= set(fakes.heap.released)

    def test_a_dictionary_without_the_key_is_unlocked(self, fakes: _Fakes, session: Any) -> None:
        handed = session()
        assert macos_ffi.session_screen_locked() is False
        assert set(handed) <= set(fakes.heap.released)

    def test_no_dictionary_is_unknown(self, session: Any) -> None:
        session(null=True)
        assert macos_ffi.session_screen_locked() is None

    def test_a_macos_without_the_symbol_is_unknown(self, fakes: _Fakes) -> None:
        assert not hasattr(fakes.cg, "CGSessionCopyCurrentDictionary")
        assert macos_ffi.session_screen_locked() is None

    def test_each_call_reads_the_dictionary_again(self, fakes: _Fakes, session: Any) -> None:
        handed = session(value=fakes.new_bool(True))
        macos_ffi.session_screen_locked()
        macos_ffi.session_screen_locked()
        assert len(handed) == 2


class TestOnlyADefiniteYesIsLocked:
    @pytest.mark.parametrize(("read", "locked"), [(True, True), (False, False), (None, False)])
    def test_unknown_reads_unlocked(
        self,
        monkeypatch: pytest.MonkeyPatch,
        session_macos: Any,
        read: "bool | None",
        locked: bool,
    ) -> None:
        monkeypatch.setattr(macos_ffi, "session_screen_locked", lambda: read)
        assert session_macos.screen_locked() is locked

    def test_a_read_that_raises_is_unlocked(
        self, monkeypatch: pytest.MonkeyPatch, session_macos: Any
    ) -> None:
        def fails() -> "bool | None":
            raise OSError("frameworks will not load")

        monkeypatch.setattr(macos_ffi, "session_screen_locked", fails)
        assert session_macos.screen_locked() is False

    def test_the_sentence_names_no_settings_and_no_foreground_input(
        self, session_macos: Any
    ) -> None:
        text = session_macos.SCREEN_LOCKED_TEXT
        assert text.startswith(_LOCKED)
        assert "Settings" not in text
        assert "password" not in text


def _no_window(fakes: _Fakes) -> None:
    fakes.ax.attrs[(_H_ELEMENT, "AXWindows")] = fakes.new_array([])


class TestTheEmptyWindowMessage:
    def test_a_locked_screen_is_named_and_the_launch_hint_dropped(
        self, fakes: _Fakes, session: Any
    ) -> None:
        session(value=fakes.new_bool(True))
        _no_window(fakes)
        with pytest.raises(ComputerUseError) as excinfo:
            snapshot_macos.build_snapshot(_APP, _req())
        message = str(excinfo.value)
        assert "exposed no accessible window (AX error 0)" in message
        assert _LOCKED in message
        assert "Electron" not in message

    def test_a_lock_stored_as_a_number_is_named_too(self, fakes: _Fakes, session: Any) -> None:
        session(value=fakes.new_number(1))
        _no_window(fakes)
        with pytest.raises(ComputerUseError) as excinfo:
            snapshot_macos.build_snapshot(_APP, _req())
        assert _LOCKED in str(excinfo.value)

    @pytest.mark.parametrize("stage", ["unlocked", "no-dictionary", "no-symbol"])
    def test_unlocked_or_unknown_keeps_the_launch_hint(
        self, fakes: _Fakes, session: Any, stage: str
    ) -> None:
        if stage == "unlocked":
            session()
        elif stage == "no-dictionary":
            session(null=True)
        _no_window(fakes)
        with pytest.raises(ComputerUseError) as excinfo:
            snapshot_macos.build_snapshot(_APP, _req())
        message = str(excinfo.value)
        assert "Electron apps may need a moment after launch." in message
        assert _LOCKED not in message

    def test_the_lock_is_read_again_on_the_next_read(self, fakes: _Fakes, session: Any) -> None:
        session(value=fakes.new_bool(True))
        _no_window(fakes)
        with pytest.raises(ComputerUseError) as locked:
            snapshot_macos.build_snapshot(_APP, _req())
        session()
        with pytest.raises(ComputerUseError) as unlocked:
            snapshot_macos.build_snapshot(_APP, _req())
        assert _LOCKED in str(locked.value)
        assert _LOCKED not in str(unlocked.value)

    def test_a_window_that_reads_never_asks_for_the_lock(self, fakes: _Fakes, session: Any) -> None:
        """The lock is read only to explain an empty read, so a walk pays nothing for it."""
        handed = session(value=fakes.new_bool(True))
        _stage_window(fakes, children=[{"role": "AXButton", "title": "OK"}])
        snap = snapshot_macos.build_snapshot(_APP, _req())
        assert snap.window_title == "Fixture Window"
        assert handed == []


class TestTheRefusalWithoutTheGrant:
    """``-25211`` is macOS refusing a process without Accessibility: waiting cannot help."""

    @pytest.mark.parametrize("locked", [False, True])
    def test_it_drops_the_launch_hint_and_a_lock_still_wins(
        self, monkeypatch: pytest.MonkeyPatch, session_macos: Any, locked: bool
    ) -> None:
        monkeypatch.setattr(macos_ffi, "ax_read_timed_out", lambda: False)
        monkeypatch.setattr(session_macos, "screen_locked", lambda: locked)
        message = str(snapshot_macos._no_window(_APP, macos_ffi.AX_ERR_API_DISABLED))
        assert "(AX error -25211)" in message
        assert "Electron" not in message
        if locked:
            assert _LOCKED in message
        else:
            assert "no Accessibility permission" in message
            assert "Privacy & Security > Accessibility" in message
