"""``sky_click`` — the quarantined PRIVATE SkyLight path (``macos_skylight``).

This is the one module in the package built on the private SkyLight framework, so the
tests are shaped differently from the rest of the suite: they pin the BYTES and the
ORDER, because those are the parts a future edit can change without any type checker or
linter noticing, and the failure mode is not an exception — it is a click delivered
to the wrong window.

Four properties matter:

* **the activation record's byte layout**, offset by offset. A shifted field means
  the window server focuses a different window (or nothing) and the click lands on
  whatever is frontmost — silently;
* **the event recipe's order and its primer pair**. The primer down/up at (-1, -1)
  is not a retry; it is what makes the following pair route to the TARGET window.
  Dropping it is a silent mis-delivery, so its presence is asserted directly;
* **fail-closed degradation.** Every entry point must refuse in prose that names
  ``app_post`` when a symbol is missing, so a future macOS that drops
  one costs the model one clear refusal rather than a crash. Only
  ``SLEventPostToPid`` has a public substitute;
* **one file per private symbol.** Every private Apple symbol the computer-use
  package binds is pinned to the one file allowed to bind it, so the review boundary
  for a macOS release that breaks one is a single file.

Nothing here touches the real window server: the SPI is faked, so these run on
Linux CI identically.
"""

from __future__ import annotations

import ast
import ctypes
import importlib
import importlib.util
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Iterator
from unittest.mock import patch

import pytest
from named_cases_helpers import named_cases

from kiro_crew.computer_use import macos_ffi
from kiro_crew.computer_use import macos_skylight as sky
from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import (
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    CLICK_METHODS,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    POINTER_MOVING_METHODS,
    ComputerUseError,
)
from kiro_crew.testing.clock import ManualClock


class TestTheActivationRecordBytes:
    """Pinned offset by offset. See the module docstring for why."""

    def test_length_and_self_describing_size(self):
        record = sky.activation_record(1, focused=True)
        assert len(record) == 0xF8
        # The record carries its own length at 0x04; a mismatch is rejected.
        assert record[0x04] == 0xF8

    def test_kind_byte_marks_it_as_an_activation(self):
        assert sky.activation_record(1, focused=True)[0x08] == 0x0D

    def test_window_id_is_LITTLE_endian_at_0x3C(self):
        """Byte order is the silent one: big-endian here names a different window."""
        record = sky.activation_record(0x12345678, focused=True)
        assert record[0x3C:0x40] == b"\x78\x56\x34\x12"

    def test_focus_flag_distinguishes_activate_from_deactivate(self):
        assert sky.activation_record(1, focused=True)[0x8A] == 0x01
        assert sky.activation_record(1, focused=False)[0x8A] == 0x02

    def test_the_two_records_differ_ONLY_in_the_focus_flag(self):
        """A deactivate that differed elsewhere would leave focus stuck on."""
        on = sky.activation_record(0xABCD, focused=True)
        off = sky.activation_record(0xABCD, focused=False)
        differing = [i for i in range(len(on)) if on[i] != off[i]]
        assert differing == [0x8A]

    def test_an_oversized_window_id_is_masked_not_overflowed(self):
        """A 4-byte field must never raise or corrupt neighbouring offsets."""
        record = sky.activation_record(0x1_0000_0001, focused=True)
        assert len(record) == 0xF8
        assert record[0x3C:0x40] == b"\x01\x00\x00\x00"


class TestTheKeyWindowRecords:
    """A press and a release at no point, for one window. The bytes are observed ABI."""

    def test_the_layout(self):
        press, release = sky.key_window_records(0x12345678)
        for record, kind in ((press, 0x01), (release, 0x02)):
            assert len(record) == record[0x04] == 0xF8
            assert record[0x08] == kind
            assert record[0x20:0x30] == b"\xff" * 16
            assert record[0x3A] == 0x10
            assert record[0x3C:0x40] == b"\x78\x56\x34\x12"
            assert record[0x8A] == 0
        assert [i for i in range(0xF8) if press[i] != release[i]] == [0x08]


class _KeyWindowSpi:
    """The four calls ``key_window`` makes, recording what each record was."""

    capability = sky.SkyLightCapability()

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.front = 1
        self.fail_on = ""

    def get_process_for_pid(self, pid, buffer) -> int:
        buffer[0] = pid.value
        return 0

    def get_front_process(self, buffer) -> int:
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_uint8))[0] = self.front
        return 0

    def post_event_record(self, psn, record) -> int:
        assert ctypes.cast(psn, ctypes.POINTER(ctypes.c_uint8))[0] == 5
        names = {(0x0D, 1): "activate", (0x0D, 2): "release", (1, 0): "press", (2, 0): "up"}
        name = names[(record[0x08], record[0x8A])]
        if name == self.fail_on:
            return 1000
        self.sent.append(name)
        return 0


class TestTheBorrowedKeyWindow:
    @pytest.fixture
    def spi(self, monkeypatch) -> _KeyWindowSpi:
        spi = _KeyWindowSpi()
        self.frontmost: list = [False]
        clock = ManualClock()
        clock.install(monkeypatch, sky)
        monkeypatch.setattr(sky, "_get_spi", lambda: spi)
        monkeypatch.setattr(sky, "_window_is_current", lambda window_id, pid: window_id == 9)
        monkeypatch.setattr(sky.apps_macos, "reads_as_frontmost", lambda pid: self.frontmost[0])
        return spi

    def test_a_borrowed_app_is_in_front_only_when_the_window_server_says_so(self, spi):
        """The person who types in another app meanwhile has not taken this one back."""
        with sky.key_window(5, 9):
            self.frontmost[0] = True
            assert sky.apps_macos.is_frontmost(5) is False
            assert sky.apps_macos.is_frontmost(6) is True
            spi.front = 5
            assert sky.apps_macos.is_frontmost(5) is True
        assert sky.apps_macos.borrowed_fronts == {}, "the person has it in front now"

    def test_a_busy_borrowed_app_is_not_asked(self, spi):
        self.frontmost[0] = None
        with sky.key_window(5, 9):
            assert sky.apps_macos.is_frontmost(5) is False

    def test_the_borrow_is_known_from_the_first_record_to_the_last(self, spi, monkeypatch):
        """The app calls itself frontmost from the first one until it has read the last."""
        seen: list[tuple[str, object]] = []
        real = spi.post_event_record

        def post(psn, record):
            answer = real(psn, record)
            self.frontmost[0] = True
            seen.append((spi.sent[-1], sky.apps_macos.is_frontmost(5)))
            return answer

        def released(pid):
            seen.append(("waits", sky.apps_macos.is_frontmost(5)))
            return True

        monkeypatch.setattr(spi, "post_event_record", post)
        monkeypatch.setattr(sky, "_await_released", released)
        with sky.key_window(5, 9):
            pass
        names = ("activate", "press", "up", "release", "waits")
        assert seen == [(name, False) for name in names]

    @pytest.mark.parametrize("fail_on", ["", "press"])
    def test_each_borrow_is_recorded_once_from_its_first_record_on(self, spi, fail_on):
        spi.fail_on = fail_on
        call = sky.served_call.ServedCall(borrowed=lambda: spi.sent.append("audit"))
        with sky.served_call.serving(call):
            with pytest.raises(ComputerUseError) if fail_on else nullcontext():
                with sky.key_window(5, 9):
                    pass
        assert spi.sent[:2] == ["activate", "audit"]
        assert spi.sent.count("audit") == 1

    def test_neither_a_borrow_nor_a_click_starts_after_stop(self, spi, monkeypatch):
        """The driver read the window, or waited for the lock, since the call was let through."""
        monkeypatch.setattr(sky, "_built_recipe", lambda *a, **k: nullcontext([]))
        call = sky.served_call.ServedCall(refusal=lambda: "stopped by the person")
        with sky.served_call.serving(call):
            with pytest.raises(ComputerUseError, match="stopped"):
                with sky.key_window(5, 9):
                    pytest.fail("the block ran")
            with pytest.raises(ComputerUseError, match="stopped"):
                sky.sky_click(
                    pid=5,
                    window_id=9,
                    screen_x=10,
                    screen_y=10,
                    window_x=5,
                    window_y=5,
                    window_width=100,
                    window_height=100,
                    window_origin=(5.0, 5.0),
                )
        assert spi.sent == []

    @pytest.mark.parametrize("made", [1, 2])
    def test_a_stop_between_two_presses_holds_the_next_one_back(self, spi, monkeypatch, made):
        """Also of a click that a person allowed. The first press is the one off the window."""
        steps = [(step, step) for step in sky.click_recipe(2)]
        monkeypatch.setattr(sky, "_built_recipe", lambda *a, **k: nullcontext(steps))
        monkeypatch.setattr(sky.apps_macos, "window_changed", lambda *_: "")
        held: list = []
        spi.post_to_pid = lambda _pid, step: held.append(macos_ffi._mouse_presses(step.event_type))
        call = sky.served_call.ServedCall(
            ended=lambda: "stopped" if held.count(True) >= made else None
        )
        with sky.served_call.serving(call):
            with pytest.raises(ComputerUseError, match="stopped"):
                sky.sky_click(
                    pid=5,
                    window_id=9,
                    screen_x=10,
                    screen_y=10,
                    window_x=5,
                    window_y=5,
                    window_width=100,
                    window_height=100,
                    window_origin=(5.0, 5.0),
                    click_count=2,
                )
        assert (held.count(True), held.count(False)) == (made, made)
        assert spi.sent == ["activate", "release"]

    def test_the_window_is_made_key_and_given_back(self, spi):
        with sky.key_window(5, 9) as borrowed:
            assert borrowed is True
            assert spi.sent == ["activate", "press", "up"]
        assert spi.sent[3:] == ["release"]

    def test_it_is_given_back_when_the_block_raises(self, spi):
        with pytest.raises(ValueError):
            with sky.key_window(5, 9):
                raise ValueError
        assert spi.sent[-1] == "release"

    def test_an_app_the_user_brought_forward_meanwhile_keeps_its_focus(self, spi):
        with sky.key_window(5, 9):
            spi.front = 5
        assert "release" not in spi.sent

    def test_a_front_that_cannot_be_read_at_the_end_is_left_alone(self, spi):
        with sky.key_window(5, 9):
            spi.get_front_process = None
        assert "release" not in spi.sent

    def test_an_app_in_front_is_not_borrowed(self, spi):
        spi.front = 5
        with sky.key_window(5, 9) as borrowed:
            assert borrowed is False
        assert spi.sent == []

    def test_a_window_server_that_does_not_say_who_is_in_front_refuses(self, spi, monkeypatch):
        """Posted as it is, a formula would lose its first character."""
        monkeypatch.setattr(spi, "get_front_process", lambda buffer: 1)
        with pytest.raises(ComputerUseError, match="nothing was sent"):
            with sky.key_window(5, 9):
                pytest.fail("the block ran")
        assert spi.sent == []

    def test_a_macos_without_the_front_call_borrows_nothing(self, spi):
        spi.get_front_process = None
        with sky.key_window(5, 9) as borrowed:
            assert borrowed is False
        assert spi.sent == []

    def test_an_app_that_goes_on_calling_itself_in_front_is_answered_for(self, spi, monkeypatch):
        """Else a person who types in the app in front would pause the desktop run."""
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/an/app")
        with sky.key_window(5, 9):
            self.frontmost[0] = True
        assert spi.sent[-1] == "release"
        assert sky.apps_macos.is_frontmost(5) is False
        assert 5 in sky.apps_macos.borrowed_fronts
        self.frontmost[0] = False
        assert sky.apps_macos.is_frontmost(5) is False
        assert sky.apps_macos.borrowed_fronts == {}, "the app has said so itself"

    def test_the_person_in_another_app_does_not_stop_a_background_click(self, spi, monkeypatch):
        """The clicked app calls itself in front for the time of the click's own focus."""
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/an/app")
        monkeypatch.setattr(sky, "_built_recipe", lambda *a, **k: nullcontext([]))
        monkeypatch.setattr(sky, "_post_recipe", lambda *a, **k: spi.sent.append("click"))
        monkeypatch.setattr(sky.apps_macos, "window_changed", lambda *_: "")
        real = spi.post_event_record

        def activates(psn, record) -> int:
            answer = real(psn, record)
            self.frontmost[0] = spi.sent[-1] == "activate"
            return answer

        monkeypatch.setattr(spi, "post_event_record", activates)
        taken = "the person took the app back"
        call = sky.served_call.ServedCall(
            refusal=lambda: taken if sky.apps_macos.is_frontmost(5) else None
        )
        with sky.served_call.serving(call):
            sky.sky_click(
                pid=5,
                window_id=9,
                screen_x=10,
                screen_y=10,
                window_x=5,
                window_y=5,
                window_width=100,
                window_height=100,
                window_origin=(5.0, 5.0),
            )
        assert spi.sent == ["activate", "click", "release"]
        assert sky.apps_macos.is_frontmost(5) is False
        assert sky.apps_macos.borrowed_fronts == {}, "nothing is left once the app agrees"

    @pytest.mark.parametrize(
        "keys_of, refused, told",
        [
            (7, 0, ["release", "activate"]),
            (7, 1, ["release", "activate", "activate"]),
            (5, 0, []),
            (0, 0, []),
        ],
        ids=["a panel", "a panel, refused once", "it", "?"],
    )
    def test_an_app_in_front_without_the_keyboard_hears_that_it_is_active(
        self, spi, monkeypatch, keys_of, refused, told
    ):
        """Chrome in front drops the click while a panel that took no front has the keys."""
        self.frontmost[0] = True
        real, answers = spi.post_event_record, iter([0] + [1] * refused)
        monkeypatch.setattr(
            spi, "post_event_record", lambda psn, record: real(psn, record) or next(answers, 0)
        )
        monkeypatch.setattr(sky, "_built_recipe", lambda *a, **k: nullcontext([]))
        monkeypatch.setattr(sky, "_post_recipe", lambda *a, **k: spi.sent.append("click"))
        monkeypatch.setattr(sky.apps_macos, "window_changed", lambda *_: "")
        asked: list[tuple[object, str]] = []

        def focused(elem, name):
            asked.append((elem, name))
            return nullcontext((keys_of, 0))

        monkeypatch.setattr(macos_ffi, "ax_system_wide", lambda: nullcontext("every app"))
        monkeypatch.setattr(macos_ffi, "ax_owned_attr", focused)
        monkeypatch.setattr(macos_ffi, "ax_pid", lambda app: app)
        sky.sky_click(
            pid=5,
            window_id=9,
            screen_x=10,
            screen_y=10,
            window_x=5,
            window_y=5,
            window_width=100,
            window_height=100,
            window_origin=(5.0, 5.0),
        )
        assert spi.sent == [*told, "click"], "it stays active, and nothing is taken from it"
        assert asked == [("every app", "AXFocusedApplication")]
        assert sky.apps_macos.borrowed_fronts == {}

    def test_a_borrow_that_fails_keeps_the_answer_of_the_one_before(self, spi, monkeypatch):
        """The app still calls itself in front from the first borrow."""
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "/an/app")
        with sky.key_window(5, 9):
            self.frontmost[0] = True
        spi.fail_on = "activate"
        with pytest.raises(ComputerUseError, match="nothing was sent"):
            with sky.key_window(5, 9):
                pytest.fail("the block ran")
        assert sky.apps_macos.is_frontmost(5) is False

    def test_an_app_that_quit_leaves_no_entry(self, spi, monkeypatch):
        monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: "")
        with sky.key_window(5, 9):
            self.frontmost[0] = None
        with sky.key_window(5, 9):
            assert list(sky.apps_macos.borrowed_fronts) == [5]
            self.frontmost[0] = False
        assert sky.apps_macos.borrowed_fronts == {}

    def test_no_window_borrows_nothing(self, spi):
        with sky.key_window(5, 0) as borrowed:
            assert borrowed is False
        assert spi.sent == []

    @pytest.mark.parametrize(("owner", "refused"), [(5, False), (6, True), (None, True)])
    def test_a_window_off_the_screen_borrows_nothing_and_a_gone_one_refuses(
        self, spi, monkeypatch, owner, refused
    ):
        identity = owner and macos_ffi.WindowIdentity(pid=owner, layer=0, bounds=(0, 0, 9, 9))
        monkeypatch.setattr(macos_ffi, "window_identity", lambda window_id: identity)
        if refused:
            with pytest.raises(ComputerUseError, match="nothing was sent"):
                with sky.key_window(5, 8):
                    pytest.fail("the block ran")
        else:
            with sky.key_window(5, 8) as borrowed:
                assert borrowed is False
        assert spi.sent == []

    def test_without_the_private_symbols_nothing_is_borrowed(self, spi):
        spi.capability = sky.SkyLightCapability(missing_symbols=("SLPSPostEventRecordTo",))
        with sky.key_window(5, 9) as borrowed:
            assert borrowed is False
        assert spi.sent == []

    @pytest.mark.parametrize(
        ("fail_on", "sent"), [("activate", []), ("up", ["activate", "press", "release"])]
    )
    def test_a_refused_borrow_refuses_the_input(self, spi, fail_on, sent):
        """Sent as it is, a formula would lose its first character."""
        spi.fail_on = fail_on
        with pytest.raises(ComputerUseError, match="nothing was sent"):
            with sky.key_window(5, 9):
                pytest.fail("the block ran")
        assert spi.sent == sent


class TestTheClickRecipe:
    def test_a_single_click_is_move_then_primer_pair_then_one_target_pair(self):
        steps = sky.click_recipe(1)
        assert len(steps) == 5
        # The move comes FIRST and is aimed at the target.
        assert steps[0].at_target is True
        # Then the primer pair, which is NOT at the target.
        assert [s.at_target for s in steps[1:3]] == [False, False]
        assert [s.at_target for s in steps[3:]] == [True, True]

    def test_a_double_click_adds_a_SECOND_target_pair_with_click_state_2(self):
        """AppKit reads ``NSEvent.clickCount`` from the click-state field, so a double
        click is one sequence with states 1 then 2 — not two separate clicks."""
        steps = sky.click_recipe(2)
        assert len(steps) == 7
        target_states = [s.click_state for s in steps if s.at_target][1:]
        assert target_states == [1, 1, 2, 2]

    def test_the_primer_pair_is_always_present(self):
        """It is what routes the real pair to the TARGET window rather than the front
        one. A future edit that "optimises" it away is a silent mis-delivery."""
        for count in (1, 2):
            assert any(not s.at_target for s in sky.click_recipe(count)), count

    def test_the_last_step_has_no_trailing_delay(self):
        """A trailing sleep would add latency to every click for nothing."""
        assert sky.click_recipe(1)[-1].delay_after == 0
        assert sky.click_recipe(2)[-1].delay_after == 0

    @pytest.mark.parametrize("count", [0, 3, -1, 99])
    def test_an_unsupported_count_refuses_and_names_app_post(self, count):
        """Only 1 and 2 are in the observed recipe. Inventing a third pair would be
        guessing at ABI, so the refusal points at the public method instead."""
        with pytest.raises(ComputerUseError) as exc:
            sky.click_recipe(count)
        assert "app_post" in str(exc.value)


class TestFailClosedWhenTheSPIIsAbsent:
    """A future macOS that drops a private symbol must cost one clear refusal."""

    @staticmethod
    def _unavailable(reason: str = "missing private symbols: SLPSPostEventRecordTo"):
        return sky.SkyLightCapability(missing_symbols=("SLPSPostEventRecordTo",))

    def test_capability_reports_the_missing_symbol_by_name(self):
        cap = self._unavailable()
        assert cap.is_available is False
        assert "SLPSPostEventRecordTo" in cap.reason

    def test_a_load_failure_is_reported_separately_from_a_missing_symbol(self):
        cap = sky.SkyLightCapability(
            load_error="the private SkyLight framework could not be loaded"
        )
        assert cap.is_available is False
        assert "SkyLight" in cap.reason

    def test_an_available_capability_has_an_empty_reason(self):
        assert sky.SkyLightCapability().is_available is True
        assert sky.SkyLightCapability().reason == ""

    def test_sky_click_refuses_and_names_app_post_when_unavailable(self):
        class _Spi:
            capability = sky.SkyLightCapability(missing_symbols=("SLPSPostEventRecordTo",))

        with patch.object(sky, "_get_spi", return_value=_Spi()):
            with pytest.raises(ComputerUseError) as exc:
                sky.sky_click(
                    pid=1,
                    window_id=2,
                    screen_x=10,
                    screen_y=10,
                    window_x=5,
                    window_y=5,
                    window_width=100,
                    window_height=100,
                    window_origin=(5.0, 5.0),
                )
        message = str(exc.value)
        assert "app_post" in message
        assert "SLPSPostEventRecordTo" in message

    @pytest.mark.parametrize(
        ("absent", "refused"),
        [
            ("SLEventPostToPid", ()),
            ("SLEventSetIntegerValueField", ("SLEventSetIntegerValueField",)),
            ("SLPSPostEventRecordTo", ("SLPSPostEventRecordTo",)),
        ],
    )
    def test_only_the_post_has_a_substitute(self, monkeypatch, absent, refused):
        class _Library:
            def __init__(self, path: str) -> None: ...

            def __getattr__(self, symbol: str) -> SimpleNamespace:
                if symbol == absent:
                    raise AttributeError(symbol)
                return SimpleNamespace()

        monkeypatch.setattr(sky, "platform_compat", SimpleNamespace(IS_MACOS=True))
        monkeypatch.setattr(sky, "_dlopen", _Library)
        spi = sky._SkyLightSPI()
        assert spi.capability.missing_symbols == refused
        assert (spi.post_to_pid is None) is (absent == "SLEventPostToPid")


class TestGeometryIsValidatedBeforeAnyEventIsPosted:
    """A point outside the window would be routed by the window server to nothing —
    or worse, clamped. Refusing tells the model to re-snapshot instead."""

    @staticmethod
    def _available_spi():
        class _Spi:
            capability = sky.SkyLightCapability()

        return _Spi()

    @pytest.mark.parametrize(
        "window_x,window_y",
        [(-1, 5), (5, -1), (101, 5), (5, 101), (float("nan"), 5)],
    )
    def test_a_point_outside_the_window_refuses(self, window_x, window_y):
        with patch.object(sky, "_get_spi", return_value=self._available_spi()):
            with pytest.raises(ComputerUseError):
                sky.sky_click(
                    pid=1,
                    window_id=2,
                    screen_x=10,
                    screen_y=10,
                    window_x=window_x,
                    window_y=window_y,
                    window_width=100,
                    window_height=100,
                    window_origin=(5.0, 5.0),
                )

    def test_a_zero_sized_window_refuses(self):
        with patch.object(sky, "_get_spi", return_value=self._available_spi()):
            with pytest.raises(ComputerUseError):
                sky.sky_click(
                    pid=1,
                    window_id=2,
                    screen_x=1,
                    screen_y=1,
                    window_x=0,
                    window_y=0,
                    window_width=0,
                    window_height=0,
                    window_origin=(1.0, 1.0),
                )

    def test_a_missing_window_id_refuses_and_names_app_post(self):
        """This path routes BY window id; there is nothing to address without one."""
        with patch.object(sky, "_get_spi", return_value=self._available_spi()):
            with pytest.raises(ComputerUseError) as exc:
                sky.sky_click(
                    pid=1,
                    window_id=0,
                    screen_x=1,
                    screen_y=1,
                    window_x=0,
                    window_y=0,
                    window_width=10,
                    window_height=10,
                    window_origin=(1.0, 1.0),
                )
        assert "app_post" in str(exc.value)


class TestTheMethodIsShippedButNeverImplicit:
    """The security shape of adding a private-API method.

    It is available BY NAME and unreachable otherwise — the same contract ``global``
    has, for the same reason: a model that did not ask for a private-API path must
    never be given one.
    """

    def test_sky_click_is_a_shipped_method(self):
        assert CLICK_METHOD_SKY_CLICK in CLICK_METHODS

    def test_auto_NEVER_resolves_to_sky_click(self):
        from kiro_crew.computer_use import policy

        for element_index, point in [(0, None), (None, (5.0, 5.0)), (0, (5.0, 5.0))]:
            resolved = policy.resolve_click_method(
                CLICK_METHOD_AUTO, element_index=element_index, point=point
            )
            assert resolved != CLICK_METHOD_SKY_CLICK, (element_index, point)
            assert resolved != CLICK_METHOD_GLOBAL, (element_index, point)

    def test_sky_click_does_NOT_move_the_operators_pointer(self):
        """The whole point of the method: a background click that leaves the cursor
        alone. If it ever joins this set, the Settings copy becomes false."""
        assert CLICK_METHOD_SKY_CLICK not in POINTER_MOVING_METHODS


_SKYLIGHT_FILE = "macos_skylight.py"
_BIND_FILE = "macos_ffi_bind.py"
_WINDOW_FILE = "macos_ffi_window.py"
#: The directory every private Apple framework loads from. It is not a symbol, but a
#: string that holds it loads a private framework, so it is pinned the same way.
_PRIVATE_FRAMEWORK_DIR = "PrivateFrameworks"

#: Each private Apple symbol the computer-use package binds, and the one file (relative
#: to the package) allowed to spell it in code. The SkyLight symbols are bound by the
#: quarantined ``macos_skylight._SkyLightSPI``. A private-but-stable lookup that has a
#: documented fallback is an optional row of ``macos_ffi_bind._OPTIONAL_FN_SPECS``, and
#: its caller reads the bound function through an accessor in that same file. A key of
#: a dictionary a public call returns is no symbol, but it is private all the same, so
#: the session dictionary's screen-lock key is pinned to the file that reads it.
PRIVATE_SYMBOL_FILES: dict[str, str] = {
    _PRIVATE_FRAMEWORK_DIR: _SKYLIGHT_FILE,
    "CGEventSetWindowLocation": _SKYLIGHT_FILE,
    "CGSSessionScreenIsLocked": _WINDOW_FILE,
    "SLEventPostToPid": _SKYLIGHT_FILE,
    "SLEventSetIntegerValueField": _SKYLIGHT_FILE,
    "SLPSPostEventRecordTo": _SKYLIGHT_FILE,
    "SLSCopySpacesForWindows": _SKYLIGHT_FILE,
    "SLSGetActiveSpace": _SKYLIGHT_FILE,
    "SLSMainConnectionID": _SKYLIGHT_FILE,
    "_AXUIElementCreateWithRemoteToken": _BIND_FILE,
    "_AXUIElementGetWindow": _BIND_FILE,
    "responsibility_get_pid_responsible_for_pid": _BIND_FILE,
}

#: The public symbols bound as optional rows of ``macos_ffi_bind._OPTIONAL_FN_SPECS``,
#: each read through an accessor there that answers its absence.
PUBLIC_OPTIONAL_SYMBOLS = frozenset({"CGSessionCopyCurrentDictionary"})

#: Apple framework prefixes. Behind leading underscores they mark a private export of
#: that framework (``_AXUIElementGetWindow``, ``__CFRunLoopRun``).
_APPLE_PREFIXES = ("AX", "CF", "CG", "HI", "IO", "LS", "NS", "SL")
#: The private window-server frameworks, CoreGraphics Services and SkyLight. Their
#: exports carry the prefix with no underscore (``CGSMainConnectionID``,
#: ``SLEventPostToPid``), and the capital after it tells them from ``CGSize``.
_PRIVATE_FRAMEWORK_PREFIXES = ("CGS", "SL")
_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_ASSIGNMENT_NODES = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)
_DOCUMENTED_NODES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_CONTAINER_TYPES = (tuple, list, set, frozenset)


def _is_c_word(word: str) -> bool:
    """Whether *word* is one CamelCase word, the shape of a C export.

    Python's constants, functions and attributes carry an underscore (``_FN_SPECS``,
    ``__init__``) or are one case throughout (``_lock``), so they never match. A Python
    class name is CamelCase too, so a private class whose name starts with an Apple
    prefix (``_CGEventTap``) has the shape :func:`_looks_private` reports: rename the
    class rather than add it to the map.
    """
    return word.isidentifier() and "_" not in word and word not in (word.lower(), word.upper())


def _is_selector(word: str) -> bool:
    """Whether *word* has an Objective-C selector's shape.

    The runtime spells one ``setLevel:`` or ``initWithFrame:styleMask:``, pyobjc spells it
    ``setLevel_``, and a selector with no argument is one camel-case word
    (``windowNumber``). The last two need a capital, which keeps ctypes' ``_fields_`` and
    Python's ``_lock`` out.
    """
    if word.endswith(":"):
        parts = word[:-1].split(":")
    elif word.endswith("_") and word.lower() != word:
        parts = word[:-1].split("_")
    else:
        return word[:1].islower() and _is_c_word(word)
    return parts[0][:1].islower() and all(part.isidentifier() for part in parts)


def _looks_private(token: str) -> bool:
    """Whether *token*, a string literal or a name, has a private export's shape."""
    if _PRIVATE_FRAMEWORK_DIR in token:
        return True
    word = token.lstrip("_")
    if word != token:
        # Leading underscores mark a private C export of an Apple framework, or a
        # private selector such as one sent through the overlay's ``ObjCRuntime.sel``.
        return _is_selector(word) or (_is_c_word(word) and word.startswith(_APPLE_PREFIXES))
    return _is_c_word(word) and any(
        word.startswith(prefix) and word[len(prefix) :][:1].isupper()
        for prefix in _PRIVATE_FRAMEWORK_PREFIXES
    )


def _decoded(value: "str | bytes | bytearray") -> str:
    return value if isinstance(value, str) else bytes(value).decode("latin-1")


def _is_type_checking_block(node: ast.AST) -> bool:
    """Whether *node* is ``if TYPE_CHECKING:``, whose body never runs."""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _code_nodes(tree: ast.Module) -> Iterator[ast.AST]:
    """Every node of *tree* that runs as code.

    A docstring is prose, and the body of ``if TYPE_CHECKING:`` never runs. The
    ``macos_ffi`` facade lists its owners' names there for type checkers, which binds
    nothing; a module that reads such a name at run time reads it outside the block.
    """
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        yield node
        children = node.orelse if _is_type_checking_block(node) else ast.iter_child_nodes(node)
        docstring = (
            node.body[0]
            if isinstance(node, _DOCUMENTED_NODES) and ast.get_docstring(node, clean=False)
            else None
        )
        stack.extend(child for child in children if child is not docstring)


def _code_tokens(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The string literals, and the names read or imported, in *tree*'s code.

    Comments never reach the tree, and :func:`_code_nodes` skips docstrings, so prose may
    name a private symbol to explain a trade-off where a reader needs it. ctypes binds a
    symbol by its name as a string (``getattr(lib, "...")``, a spec row) or as an
    attribute (``lib.SymbolName``), and a module reaches another module's constant as an
    import or an attribute, so names cover all three.
    """
    strings: set[str] = set()
    names: set[str] = set()
    for node in _code_nodes(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            strings.add(_decoded(node.value))
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.update(node.name.split("."))
            if node.asname:
                names.add(node.asname)
    return strings, names


def _package_files() -> Iterator[tuple[str, ast.Module]]:
    """``(file, tree)`` for every module of the computer-use package.

    Every file is parsed, none skipped by a text filter: a scan of string VALUES cannot
    be narrowed by the source text, because adjacent literals or an escape spell a value
    the text does not hold. The package is a few dozen files, so the parse is cheap.
    """
    package = Path(sky.__file__).parent
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        yield path.relative_to(package).as_posix(), tree


def _package_code() -> Iterator[tuple[str, set[str], set[str]]]:
    """``(file, strings, names)`` for every module of the computer-use package."""
    for name, tree in _package_files():
        strings, names = _code_tokens(tree)
        yield name, strings, names


def _outside_functions(tree: ast.Module) -> Iterator[ast.AST]:
    """Every node of *tree* that is not inside a function, whose locals no module reads."""
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(c for c in ast.iter_child_nodes(node) if not isinstance(c, _FUNCTION_NODES))


def _grown_in_place(node: ast.AST) -> "tuple[ast.Name, list[ast.expr]] | None":
    """``(table, arguments)`` when *node* grows a table through a method of it.

    A statement that calls a method of a name and discards the result
    (``_ROWS.append(...)``, ``_TABLE.update(...)``, ``_TABLE["k"].add(...)``) can put
    its arguments into that name's value, so it counts as binding them there.
    """
    if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)):
        return None
    call = node.value
    if not isinstance(call.func, ast.Attribute):
        return None
    table = call.func.value
    while isinstance(table, (ast.Attribute, ast.Subscript)):
        table = table.value
    if not isinstance(table, ast.Name):
        return None
    return table, [*call.args, *(keyword.value for keyword in call.keywords)]


def _code_holders(tree: ast.Module, symbols: set[str]) -> dict[str, set[str]]:
    """The module- and class-level names in *tree*'s code whose value holds one of *symbols*.

    Found to a fixed point, so a table or a name built from such a name holds its
    symbols too. Every assignment form binds one (``=``, an annotated ``=``, ``+=`` and
    ``:=``), and so does a statement that grows a table through a method of it. Every
    branch is read, so this also sees what the import skips on this platform, which
    :func:`_value_holders` cannot.
    """
    flows: list[tuple[list[ast.expr], list[ast.expr]]] = []
    for node in _outside_functions(tree):
        if isinstance(node, _ASSIGNMENT_NODES) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            flows.append(([node.value], list(targets)))
        elif (growth := _grown_in_place(node)) is not None:
            table, arguments = growth
            flows.append((arguments, [table]))
    holders: dict[str, set[str]] = {}
    changed = True
    while changed:
        changed = False
        for sources, targets in flows:
            held: set[str] = set()
            for node in (inner for source in sources for inner in ast.walk(source)):
                if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
                    held.update(s for s in symbols if s in _decoded(node.value))
                elif isinstance(node, ast.Name):
                    held.update(holders.get(node.id, ()))
            for target in targets:
                for node in ast.walk(target):
                    if isinstance(node, ast.Name) and not held <= holders.get(node.id, set()):
                        holders.setdefault(node.id, set()).update(held)
                        changed = True
    return holders


def _held_by(value: object, symbols: set[str], seen: set[int]) -> set[str]:
    """The *symbols* in *value*: a string, or a string anywhere inside a container."""
    if isinstance(value, (str, bytes, bytearray)):
        return {symbol for symbol in symbols if symbol in _decoded(value)}
    if isinstance(value, dict):
        items = [*value.keys(), *value.values()]
    elif isinstance(value, _CONTAINER_TYPES):
        items = list(value)
    else:
        return set()
    if id(value) in seen:
        return set()
    seen.add(id(value))
    return {symbol for item in items for symbol in _held_by(item, symbols, seen)}


def _value_holders(module: ModuleType, symbols: set[str]) -> dict[str, set[str]]:
    """The module- and class-level names of *module* whose value holds one of *symbols*.

    Read from the values the module holds once its import ran, so however a value was
    built is one rule: a table grown in place, a name a loop binds, a ``global`` set by a
    function the import calls. A class the module defines is read the same way. A dunder
    is the interpreter's (``__doc__`` is prose), and a function's locals are gone.
    """
    holders: dict[str, set[str]] = {}
    scopes: list[object] = [module]
    read: set[int] = set()
    while scopes:
        scope = scopes.pop()
        if id(scope) in read:
            continue
        read.add(id(scope))
        for name, value in vars(scope).items():
            if name.startswith("__") and name.endswith("__"):
                continue
            if isinstance(value, type):
                if value.__module__ == module.__name__:
                    scopes.append(value)
            elif held := _held_by(value, symbols, set()):
                holders.setdefault(name, set()).update(held)
    return holders


def _owners() -> Iterator[tuple[ModuleType, ast.Module, set[str]]]:
    """``(module, tree, owned)`` for each owner file and the symbols it owns."""
    package = Path(sky.__file__).parent
    for owner in sorted(set(PRIVATE_SYMBOL_FILES.values())):
        owned = {symbol for symbol, file in PRIVATE_SYMBOL_FILES.items() if file == owner}
        module = importlib.import_module(
            f"{sky.__package__}.{owner.removesuffix('.py').replace('/', '.')}"
        )
        tree = ast.parse((package / owner).read_text(encoding="utf-8"))
        yield module, tree, owned


def _owner_holders() -> dict[str, set[str]]:
    """Every name in an owner file that holds one of the symbols that file owns.

    A module that reads such a name binds the symbol without spelling it, so the scan
    counts a read of one as a spelling. Both collectors feed it, so a name either sees
    counts.
    """
    holders: dict[str, set[str]] = {}
    for module, tree, owned in _owners():
        for found in (_code_holders(tree, owned), _value_holders(module, owned)):
            for name, held in found.items():
                holders.setdefault(name, set()).update(held)
    return holders


def _loaded(source: str) -> ModuleType:
    """*source* imported from a temporary file, for the value collector's own tests."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "owner.py"
        path.write_text(source, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("owner", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def _collected(collect: str, source: str, symbols: set[str]) -> dict[str, set[str]]:
    """The holders one collector, ``"code"`` or ``"value"``, finds in *source*."""
    if collect == "code":
        return _code_holders(ast.parse(source), symbols)
    return _value_holders(_loaded(source), symbols)


class TestEachPrivateSymbolHasOneFile:
    """Each private Apple symbol may be bound in one named file only.

    One file per symbol is the review boundary: when a macOS release moves an offset or
    drops a symbol, the change and its fallback live in that file, and the public
    bindings stay reviewable against Apple's documentation. A symbol is spelled in a
    file when its code holds the symbol as a string or a name, or reads a name of the
    owner that holds it (``_SYM_POST_TO_PID``, a spec table). Three seams find a symbol
    the map does not hold yet: the shape of a private export anywhere in the package,
    every symbol the SkyLight quarantine loads from a private framework, and every
    optional row of the bind table, which exists for the private-but-stable lookups.
    """

    def test_each_private_symbol_is_spelled_in_code_in_its_one_file(self):
        holders = _owner_holders()
        spellings = {
            symbol: {symbol} | {name for name, held in holders.items() if symbol in held}
            for symbol in PRIVATE_SYMBOL_FILES
        }
        spelled_in: dict[str, set[str]] = {symbol: set() for symbol in PRIVATE_SYMBOL_FILES}
        for name, strings, names in _package_code():
            for symbol, words in spellings.items():
                if words & names or any(word in text for word in words for text in strings):
                    spelled_in[symbol].add(name)
        # Equal, not a subset: a second file fails, and so does a row whose file does
        # not bind its symbol, so the map cannot go stale.
        assert spelled_in == {symbol: {owner} for symbol, owner in PRIVATE_SYMBOL_FILES.items()}

    def test_both_collectors_find_the_same_holders_in_each_owner(self):
        """The scan above counts a read of a holder as a spelling, so a collector that
        went blind would pass a second file reading ``_SYM_POST_TO_PID``.

        The two collectors read an owner two ways, its code and its values, so each is
        held to the other, owner by owner, and neither may come back empty. A collector
        that goes blind to a name differs from the other one, and one that goes blind
        to them all finds nothing. An owner name only one of them sees, such as an
        attribute of an object or a table filled in a branch for another platform,
        fails here until it is bound in one plain statement.
        """
        for module, tree, owned in _owners():
            by_code = _code_holders(tree, owned)
            assert by_code, module.__name__
            assert by_code == _value_holders(module, owned), module.__name__

    def test_every_private_looking_name_in_the_package_is_in_the_map(self):
        found = set()
        for _name, strings, names in _package_code():
            for token in strings | names:
                if _looks_private(token):
                    # A path that holds the private-framework directory is pinned by
                    # the directory itself.
                    found.add(_PRIVATE_FRAMEWORK_DIR if _PRIVATE_FRAMEWORK_DIR in token else token)
        # Equal, so the scan also proves it still finds every mapped symbol that has
        # the shape: a detector that went blind would pass a bare "nothing unmapped".
        assert found == {symbol for symbol in PRIVATE_SYMBOL_FILES if _looks_private(symbol)}

    @pytest.mark.parametrize(
        "token,expected",
        [
            ("_AXUIElementGetWindow", True),
            ("__CFRunLoopRun", True),
            ("CGSMainConnectionID", True),
            ("CGSSessionScreenIsLocked", True),
            ("SLSMainConnectionID", True),
            ("SLEventPostToPid", True),
            ("/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight", True),
            ("_setPreventsActivation:", True),
            ("_setPreventsActivation_", True),
            ("_performSelector:withObject:", True),
            ("__close:", True),
            ("_windowNumber", True),
            ("CGSize", False),
            ("CGSessionCopyCurrentDictionary", False),
            ("CGEventPostToPid", False),
            ("AXUIElementCopyAttributeValue", False),
            ("setLevel:", False),
            ("initWithContentRect:styleMask:backing:defer:", False),
            ("_FN_SPECS", False),
            ("_SkyLightSPI", False),
            # A private Python class with an Apple prefix has a private export's shape
            # too, so it is renamed rather than mapped.
            ("_CGEventTap", True),
            ("_fields_", False),
            ("_lock", False),
            ("__init__", False),
            ("__all__", False),
            ("SLEEP", False),
        ],
    )
    def test_the_shape_tells_a_private_export_from_a_public_or_python_name(self, token, expected):
        assert _looks_private(token) is expected

    def test_a_type_checking_block_and_a_docstring_spell_nothing(self):
        """The facade's ``TYPE_CHECKING`` manifest names every owner name, the bind
        table included, and never runs. Code after the block still counts."""
        tree = ast.parse(
            '"""Reads _OPTIONAL_FN_SPECS."""\n'
            "if TYPE_CHECKING:\n"
            "    from owner import _OPTIONAL_FN_SPECS\n"
            "else:\n"
            "    from owner import _SKYLIGHT_PATH\n"
            "def f():\n"
            '    """Calls SLEventPostToPid."""\n'
            "    return lib.SLPSPostEventRecordTo\n"
        )
        strings, names = _code_tokens(tree)
        assert "_OPTIONAL_FN_SPECS" not in names
        assert not any("SLEventPostToPid" in text for text in strings)
        assert {"_SKYLIGHT_PATH", "SLPSPostEventRecordTo"} <= names

    @pytest.mark.parametrize("collect", ["code", "value"])
    def test_a_function_local_is_not_a_holder(self, collect):
        """Another module cannot read a local, and a local named ``fn`` or ``post`` would
        otherwise make every module that uses the same word a second file."""
        source = (
            '_SYM = "SLEventPostToPid"\n'
            "_ROWS = ((_SYM, 1),)\n"
            "class Spec:\n"
            "    ROW = _ROWS[0]\n"
            "def bind():\n"
            "    post = _SYM\n"
        )
        assert _collected(collect, source, {"SLEventPostToPid"}) == {
            "_SYM": {"SLEventPostToPid"},
            "_ROWS": {"SLEventPostToPid"},
            "ROW": {"SLEventPostToPid"},
        }

    @pytest.mark.parametrize("collect", ["code", "value"])
    def test_every_assignment_form_builds_a_holder(self, collect):
        """A table grown with ``+=`` or a name bound with ``:=`` hands the symbol to a
        module that reads it as surely as ``=`` does."""
        source = (
            '_SYM = "SLEventPostToPid"\n'
            "_ROWS: tuple = ()\n"
            "_ROWS += ((_SYM, 1),)\n"
            '_PAIR = (_NAME := "SLPSPostEventRecordTo", 2)\n'
        )
        assert _collected(collect, source, {"SLEventPostToPid", "SLPSPostEventRecordTo"}) == {
            "_SYM": {"SLEventPostToPid"},
            "_ROWS": {"SLEventPostToPid"},
            "_NAME": {"SLPSPostEventRecordTo"},
            "_PAIR": {"SLPSPostEventRecordTo"},
        }

    @pytest.mark.parametrize("collect", ["code", "value"])
    def test_a_table_grown_in_place_is_a_holder(self, collect):
        """A method that grows a table hands the symbol to a module that reads the table
        as surely as ``=`` does, whatever the method and wherever the symbol lands."""
        source = (
            '_SYM = "SLEventPostToPid"\n'
            "_ROWS: list = []\n"
            "_ROWS.append(_SYM)\n"
            "_TABLE: dict = {}\n"
            "_TABLE.update(post=_SYM)\n"
            "_KEYS: dict = {}\n"
            "_KEYS.setdefault(_SYM, 1)\n"
            '_NESTED: dict = {"rows": set()}\n'
            '_NESTED["rows"].add((_SYM,))\n'
            "class Spec:\n"
            "    ROWS: list = []\n"
            "    ROWS.extend([_SYM])\n"
        )
        assert _collected(collect, source, {"SLEventPostToPid"}) == {
            name: {"SLEventPostToPid"}
            for name in ("_SYM", "_ROWS", "_TABLE", "_KEYS", "_NESTED", "ROWS")
        }

    def test_the_value_collector_reads_whatever_the_import_built(self):
        """A loop, a ``global`` set by a function the import calls, and a symbol deep in
        a dict key are one rule when the values are read after the import."""
        module = _loaded(
            '_SYM = "SLEventPostToPid"\n'
            'for _NAME in ("SLPSPostEventRecordTo",):\n'
            "    pass\n"
            "def _bind():\n"
            "    global _BOUND\n"
            "    _BOUND = {frozenset({(1, _SYM)}): None}\n"
            "_bind()\n"
            "_SELF: list = []\n"
            "_SELF.append(_SELF)\n"
        )
        assert _value_holders(module, {"SLEventPostToPid", "SLPSPostEventRecordTo"}) == {
            "_SYM": {"SLEventPostToPid"},
            "_NAME": {"SLPSPostEventRecordTo"},
            "_BOUND": {"SLEventPostToPid"},
        }

    def test_the_code_collector_reads_a_branch_the_import_skips(self):
        """The import runs one platform's branch, so the values alone would miss a table
        filled only on another; the code is read for every branch."""
        source = (
            '_SYM = "SLEventPostToPid"\n'
            "_OTHER_PLATFORM = False\n"
            "_ROWS: list = []\n"
            "if _OTHER_PLATFORM:\n"
            "    _ROWS.append(_SYM)\n"
        )
        symbols = {"SLEventPostToPid"}
        assert _collected("code", source, symbols) == {
            "_SYM": symbols,
            "_ROWS": symbols,
        }
        assert _collected("value", source, symbols) == {"_SYM": symbols}

    def test_every_symbol_loaded_from_a_private_framework_is_in_the_map(self, monkeypatch):
        """Recorded from the real bind pass over fake libraries, so a symbol with no
        private shape (``CGEventSetWindowLocation`` lives in SkyLight despite its
        public prefix) still has to be mapped before it can be bound."""
        bound: dict[str, list[str]] = {}

        class _Library:
            def __init__(self, path: str) -> None:
                self._path = path

            def __getattr__(self, symbol: str) -> SimpleNamespace:
                bound.setdefault(self._path, []).append(symbol)
                return SimpleNamespace()

        monkeypatch.setattr(sky, "platform_compat", SimpleNamespace(IS_MACOS=True))
        monkeypatch.setattr(sky, "_dlopen", _Library)
        assert sky._SkyLightSPI().capability.is_available
        private = {
            symbol
            for path, symbols in bound.items()
            if _PRIVATE_FRAMEWORK_DIR in path
            for symbol in symbols
        }
        skylight_rows = {s for s, owner in PRIVATE_SYMBOL_FILES.items() if owner == _SKYLIGHT_FILE}
        assert private == skylight_rows - {_PRIVATE_FRAMEWORK_DIR}

    def test_every_optional_row_of_the_bind_table_is_in_the_map(self):
        """The optional rows are where a private-but-stable lookup lives, so a new one
        is mapped before it lands; a public one is named in ``PUBLIC_OPTIONAL_SYMBOLS``.
        A mapped symbol moved to the REQUIRED table, where a macOS without it would
        break the whole driver, fails here too."""
        optional = {row[1] for row in macos_ffi._OPTIONAL_FN_SPECS}
        private = {s for s, owner in PRIVATE_SYMBOL_FILES.items() if owner == _BIND_FILE}
        assert optional == private | PUBLIC_OPTIONAL_SYMBOLS

    @pytest.mark.parametrize("present", [True, False])
    def test_the_accessor_hands_over_the_bound_lookup_or_the_fallback(self, monkeypatch, present):
        """``ax_window_id`` reaches the optional symbol only through the bind file's
        accessor, so a macOS without the symbol reads as "no id", never a raise."""

        def get_window(_window, out):
            out._obj.value = 42
            return macos_ffi.AX_ERR_SUCCESS

        ax = SimpleNamespace(_AXUIElementGetWindow=get_window) if present else SimpleNamespace()
        monkeypatch.setattr(macos_ffi, "_frameworks", lambda: SimpleNamespace(ax=ax))
        assert (macos_ffi.ax_get_window_function() is get_window) is present
        assert macos_ffi.ax_window_id(object()) == (42 if present else 0)


class TestSkyClickIsLeftButtonOnly:
    """GPT 5.6 BLOCKING, confirmed: this method silently downgraded right clicks.

    ``click_recipe`` took no button at all and built the LEFT-button event codes
    unconditionally, while nothing upstream refused ``mouse_button="right"`` with
    ``click_method="sky_click"``. So a right-click request through this method
    performed a left click — "open the context menu" became "activate the control",
    which can destroy data, and it happened on a BACKGROUND window the operator
    cannot see.

    Refused rather than implemented: the observed private sequence (the primer pair,
    the focus-flag record, the nine numeric fields) was reverse-engineered for a left
    click, and the button number is one field among those. A right-click variant
    would be invented, not observed — and this module's whole discipline is that
    every constant here is observed.

    Refused rather than downgraded, for the same reason ``AX_MENU_LADDER`` never
    falls back to ``AXPress``: performing a different gesture than the one requested
    is worse than performing none.
    """

    @pytest.mark.parametrize("button", [MOUSE_BUTTON_RIGHT, MOUSE_BUTTON_MIDDLE])
    def test_the_recipe_REFUSES_a_non_left_button(self, button):
        with pytest.raises(ComputerUseError) as exc:
            sky.click_recipe(1, button)
        # Actionable: names the public method that CAN do it, so the model recovers
        # in one step instead of retrying the same refusal.
        assert "app_post" in str(exc.value)
        assert button in str(exc.value)

    def test_the_left_button_still_builds_the_recipe(self):
        """Inverse guard — the refusal must not break the only supported button."""
        assert len(sky.click_recipe(1, MOUSE_BUTTON_LEFT)) == 5

    def test_the_default_is_left_so_existing_callers_are_unchanged(self):
        assert sky.click_recipe(2) == sky.click_recipe(2, MOUSE_BUTTON_LEFT)

    @pytest.mark.parametrize("button", [MOUSE_BUTTON_RIGHT, MOUSE_BUTTON_MIDDLE])
    def test_the_DISPATCH_gate_refuses_before_a_driver_is_reached(self, button):
        """The chokepoint check, which is what the model actually hits.

        The module-level raise above is defence in depth; this is the one that turns
        the pair into a legible refusal without any private framework being loaded —
        so it holds on every platform, including the Linux and Windows CI shards.
        """
        refusal = policy.check_method_button(CLICK_METHOD_SKY_CLICK, button)
        assert refusal is not None
        assert "app_post" in refusal

    def test_the_gate_permits_every_OTHER_method_with_any_button(self):
        """The constraint belongs to this method alone. Right- and middle-click on the
        public paths are shipped features, so a gate that over-refused would remove
        them."""
        for method in CLICK_METHODS:
            if method == CLICK_METHOD_SKY_CLICK:
                continue
            for button in (MOUSE_BUTTON_RIGHT, MOUSE_BUTTON_MIDDLE, MOUSE_BUTTON_LEFT):
                assert policy.check_method_button(method, button) is None, (method, button)

    @pytest.mark.parametrize(
        (),
        [
            *named_cases("test_the_gate_permits_sky_click_with_the_left_button"),
            *named_cases("test_sky_click_accepts_the_left_button"),
        ],
    )
    def test_sky_click_with_the_left_button_is_permitted(self):
        assert policy.check_method_button(CLICK_METHOD_SKY_CLICK, MOUSE_BUTTON_LEFT) is None

    def test_the_driver_PASSES_the_button_rather_than_assuming_it(self):
        """The root cause was an omitted argument, so the fix is asserted at the call.

        A behavioural test alone would keep passing if someone dropped the argument
        again and the recipe's default silently took over — which is exactly the
        shape of the original bug.
        """
        import inspect

        from kiro_crew.computer_use import macos_driver

        source = inspect.getsource(macos_driver.MacOSBackend.click)
        assert "count=req.count, button=req.button" in source
        assert "button=button" in inspect.getsource(sky.click_at)
