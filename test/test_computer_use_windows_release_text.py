"""A refused Windows gesture says only what it really sent.

``SendInput`` inserts a prefix of its records and returns how many, and a short count
means Windows refused the rest: a low-level hook that swallows an injected event still
lets it count the event. So each text here is built from what went out, and none names
a hook:

* **Nothing went out** (the first batch inserted none, measured while the session is
  locked or disconnected): no release follows, because an up for a press that never
  went out would release the operator's own physical hold, and the refusal says nothing
  was sent and why, read after the refusal.
* **A press went out and its release did not**: the refusal names each control still
  held and, only when the gesture's action record (a button-down, the chord's key-down)
  went out, that the gesture may have landed. ``SendInput`` reaches the whole desktop,
  so it reads as macOS's ``global`` release refusal does, and one refusal row covers
  both.
* **Part went out**: only what went down is released (the chord's modifiers in reverse,
  a drag at the last point the pointer reached), and the text says what was sent.

``_send`` is replaced by a fake that inserts a set number of records per call, and the
input-desktop probe by a fixed answer, so nothing here reaches ``user32`` and every
shard runs it.
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.computer_use import macos_ffi, windows_desktop
from kiro_crew.computer_use import windows_ffi as ffi
from kiro_crew.computer_use.types import ComputerUseUnsupported, PartialPointerGesture

#: The error a refused batch reports, as measured while the session is locked.
_DENIED = 5
_DETAIL = f"Windows rejected it {ffi._RELEASE_ATTEMPTS} times, error {_DENIED}"


def _accepting(
    counts: "Sequence[int | None]", sent: "list[list[Any]] | None" = None
) -> "Callable[[Sequence[Any]], tuple[int, int]]":
    """A ``_send`` inserting ``counts[i]`` records on call ``i`` (``None`` = all of them),
    and none once *counts* runs out. A short call reports error 5. Every batch is
    appended to *sent* when it is given."""
    remaining = list(counts)

    def send(records: "Sequence[Any]") -> "tuple[int, int]":
        if sent is not None:
            sent.append(list(records))
        want = remaining.pop(0) if remaining else 0
        accepted = len(records) if want is None else want
        return accepted, 0 if accepted >= len(records) else _DENIED

    return send


@pytest.fixture(autouse=True)
def reachable(_floor_monkeypatch: pytest.MonkeyPatch) -> "list[bool | None]":
    """The input-desktop probe, answering the list's last value (``None`` until set).
    Patched through the floor's own instance, so a test's ``monkeypatch.undo()`` keeps it."""
    answer: "list[bool | None]" = [None]
    _floor_monkeypatch.setattr(windows_desktop, "input_desktop_reachable", lambda: answer[-1])
    return answer


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ffi, "_virtual_screen", lambda: (0, 0, 1920, 1200))
    a_minute = SimpleNamespace(GetDoubleClickTime=lambda: 60_000)  # no slow test run is too late
    monkeypatch.setattr(ffi, "_libraries", lambda: {"user32": a_minute})


def _flags(batches: "list[list[Any]]") -> "list[list[int]]":
    return [[record.u.mi.dwFlags for record in batch] for batch in batches]


def _nothing_sent(gesture: str, count: int, reason: str) -> str:
    return (
        f"nothing was sent: Windows accepted none of the {gesture}'s input (SendInput "
        f"inserted 0 of {count} records, error {_DENIED}), so the pointer did not move and "
        f"no key or button is held. {reason}"
    )


class TestNothingSent:
    """The first batch inserted none, so nothing went out and nothing is released."""

    @pytest.mark.parametrize(
        ("answer", "reason"),
        [
            pytest.param(False, windows_desktop.INPUT_DESKTOP_REASON, id="locked"),
            pytest.param(True, windows_desktop.UIPI_REASON, id="reachable"),
            pytest.param(None, windows_desktop.UIPI_REASON, id="unreadable"),
        ],
    )
    def test_a_click_sends_no_release_and_says_why(
        self,
        monkeypatch: pytest.MonkeyPatch,
        screen: None,
        reachable: list,
        answer: "bool | None",
        reason: str,
    ) -> None:
        reachable.append(answer)
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([0], sent))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.post_mouse_click(10.0, 20.0, button="left", count=1)
        assert str(raised.value) == _nothing_sent("click", 3, reason)
        assert not isinstance(raised.value, PartialPointerGesture), "the pointer did not move"
        assert len(sent) == 1, "an up was sent for a press that never went out"

    def test_a_drag_sends_no_release_and_no_travel(
        self, monkeypatch: pytest.MonkeyPatch, screen: None, reachable: list
    ) -> None:
        reachable.append(False)
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([0], sent))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.post_mouse_drag(
                (1.0, 2.0),
                (30.0, 40.0),
                button="left",
                points=[(1.0, 2.0), (9.0, 9.0), (30.0, 40.0)],
            )
        assert str(raised.value) == _nothing_sent("drag", 2, windows_desktop.INPUT_DESKTOP_REASON)
        assert not isinstance(raised.value, PartialPointerGesture)
        assert _flags(sent) == [
            [
                ffi.MOUSEEVENTF_MOVE | ffi.MOUSEEVENTF_ABSOLUTE | ffi.MOUSEEVENTF_VIRTUALDESK,
                ffi.MOUSEEVENTF_LEFTDOWN,
            ]
        ], "the drag travelled or released after a press that never went out"

    def test_a_chord_sends_no_release(
        self, monkeypatch: pytest.MonkeyPatch, reachable: list
    ) -> None:
        reachable.append(False)
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([0], sent))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.send_key_chord("a", ("ctrl", "shift"))
        assert str(raised.value) == _nothing_sent(
            "key press", 3, windows_desktop.INPUT_DESKTOP_REASON
        )
        assert len(sent) == 1, "a key-up was sent for a key that never went down"


class TestAPartlySentGesture:
    def test_a_chord_whose_key_did_not_go_down_releases_only_its_modifiers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ctrl and Shift went down, ``a`` did not: their ups go out, in reverse, and the
        key's up does not."""
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([2, None], sent))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.send_key_chord("a", ("ctrl", "shift"))
        assert str(raised.value) == (
            f"the key press was only partly delivered (Windows accepted 2 of 3 key-down "
            f"records, error {_DENIED}): the ctrl key and the shift key went down and were "
            "released again, and key 'a' itself was not pressed"
        )
        released = [(record.u.ki.wVk, record.u.ki.dwFlags) for record in sent[1]]
        assert released == [
            (ffi.VK_MODIFIERS["shift"], ffi.KEYEVENTF_KEYUP),
            (ffi.VK_MODIFIERS["ctrl"], ffi.KEYEVENTF_KEYUP),
        ]

    def test_a_chord_whose_modifier_release_is_rejected_never_says_it_may_have_landed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The key itself never went down, so only the modifier is named, and the key
        press is said not to have been sent."""
        monkeypatch.setattr(ffi, "_send", _accepting([1]))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.send_key_chord("a", ("ctrl", "shift"))
        message = str(raised.value)
        assert message == (
            f"the ctrl key may still be held: its release could not be posted ({_DETAIL}). "
            "The key press itself was not sent. Press and release it to clear it."
        )
        assert "may have landed" not in message
        assert "'a'" not in message and "shift" not in message

    def test_a_drag_cut_mid_travel_releases_at_the_last_point_that_went_out(
        self, monkeypatch: pytest.MonkeyPatch, screen: None
    ) -> None:
        """The press and the move to (15, 20) went out, the move to (25, 30) did not: the
        drag stops there and its up is aimed at (15, 20), never at the end."""
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([None, None, 0, None], sent))
        path = [(1.0, 2.0), (15.0, 20.0), (25.0, 30.0), (30.0, 40.0)]
        with pytest.raises(PartialPointerGesture) as raised:
            ffi.post_mouse_drag((1.0, 2.0), (30.0, 40.0), button="left", points=path)
        assert str(raised.value) == (
            f"the drag was only partly delivered: Windows refused the move to point 3 of the "
            f"4-point path (error {_DENIED}), so the left mouse button was released at "
            "(15, 20), the last point the pointer reached, and the drop may have landed there"
        )
        assert raised.value.pointer_moved is True
        assert len(sent) == 4, "the drag kept travelling after a refused move"
        aim, up = sent[-1]
        assert (aim.u.mi.dx, aim.u.mi.dy) == ffi._normalized(15.0, 20.0)
        assert up.u.mi.dwFlags == ffi.MOUSEEVENTF_LEFTUP

    @pytest.mark.parametrize(
        ("fails", "why"),
        [
            ("_send", "drag failed unexpectedly (OSError)"),
            ("_virtual_screen", "the virtual screen reported a zero extent"),
        ],
    )
    def test_a_drag_whose_travel_raises_says_that_a_part_went_out(
        self, monkeypatch: pytest.MonkeyPatch, screen: None, fails: str, why: str
    ) -> None:
        """Its button goes up at the last point that went out, which drops what it held."""
        sent: list = []
        send = _accepting([None] * 9, sent)

        def sends(records: "Sequence[Any]") -> "tuple[int, int]":
            if fails == "_send" and len(sent) == 2 and len(records) == 1:
                raise OSError("/its/own/path")
            return send(records)

        monkeypatch.setattr(ffi, "_send", sends)
        if fails == "_virtual_screen":
            size = lambda: (0, 0, 1920, 1200) if len(sent) < 2 else (0, 0, 0, 0)  # noqa: E731
            monkeypatch.setattr(ffi, "_virtual_screen", size)
        path = [(1.0, 2.0), (15.0, 20.0), (25.0, 30.0), (30.0, 40.0)]
        with pytest.raises(PartialPointerGesture) as raised:
            ffi.post_mouse_drag((1.0, 2.0), (30.0, 40.0), button="left", points=path)
        assert str(raised.value) == f"{why}. A part of the drag was already sent."
        assert raised.value.pointer_moved is True
        assert len(sent) == 3
        aim, up = sent[-1]
        assert (aim.u.mi.dx, aim.u.mi.dy) == (sent[1][0].u.mi.dx, sent[1][0].u.mi.dy)
        assert up.u.mi.dwFlags == ffi.MOUSEEVENTF_LEFTUP

    def test_a_drag_whose_press_did_not_go_out_sends_no_release(
        self, monkeypatch: pytest.MonkeyPatch, screen: None
    ) -> None:
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([1], sent))
        with pytest.raises(PartialPointerGesture) as raised:
            ffi.post_mouse_drag((1.0, 2.0), (30.0, 40.0), button="right")
        assert str(raised.value) == (
            f"the drag was only partly delivered (Windows accepted 1 of 2 input records, "
            f"error {_DENIED}): the pointer moved to the start, but the right mouse button "
            "was not pressed, so nothing was dragged"
        )
        assert raised.value.pointer_moved is True
        assert len(sent) == 1

    @pytest.mark.parametrize(
        ("batches", "ups"),
        [([1], 0), ([2], 1), ([None, 0], 0), ([None, 1], 0), ([None, 2], 1)],
        ids=["move", "first-press", "first-click", "second-move", "second-press"],
    )
    def test_a_double_click_releases_only_after_a_press_whose_up_did_not_go_out(
        self, monkeypatch: pytest.MonkeyPatch, screen: None, batches: list, ups: int
    ) -> None:
        sent: list = []
        monkeypatch.setattr(ffi, "_send", _accepting([*batches, None], sent))
        with pytest.raises(PartialPointerGesture) as raised:
            ffi.post_mouse_click(10.0, 20.0, button="left", count=2)
        assert len(sent) == len(batches) + ups
        assert _flags(sent[len(batches) :]) == [[ffi.MOUSEEVENTF_LEFTUP]] * ups
        accepted = sum(3 if one is None else one for one in batches)
        if accepted == 1:
            assert str(raised.value).endswith(
                "the pointer moved to the point, but the left mouse button was not pressed, "
                "so nothing was clicked"
            )
        else:
            assert str(raised.value) == (
                f"the click was only partly delivered (Windows accepted {accepted} of 6 input "
                f"records, error {_DENIED}): the left mouse button was pressed and released "
                "at the point, so the click may have landed"
            )


class TestARejectedRelease:
    """A press went out and its release did not, so the control may still be held."""

    @pytest.mark.parametrize("button", ["left", "right", "middle"])
    def test_a_click_names_its_button_and_says_it_may_have_landed(
        self, monkeypatch: pytest.MonkeyPatch, screen: None, button: str
    ) -> None:
        # The click batch is cut after its press, then every release attempt is rejected.
        monkeypatch.setattr(ffi, "_send", _accepting([2]))
        with pytest.raises(PartialPointerGesture) as raised:
            ffi.post_mouse_click(10.0, 20.0, button=button, count=1)
        assert str(raised.value) == (
            f"the {button} mouse button may still be held: its release could not be posted "
            f"({_DETAIL}). The click may have landed. Press and release it to clear it."
        )
        assert raised.value.pointer_moved is True

    def test_a_drag_names_only_the_button_not_its_aiming_move(
        self, monkeypatch: pytest.MonkeyPatch, screen: None
    ) -> None:
        # The press and the travel land; each attempt at the aimed release lands only its move.
        monkeypatch.setattr(ffi, "_send", _accepting([None, None, 1, 1, 1]))
        with pytest.raises(PartialPointerGesture) as raised:
            ffi.post_mouse_drag((1.0, 2.0), (30.0, 40.0), button="right")
        assert str(raised.value) == (
            "the right mouse button may still be held: its release could not be posted "
            f"({_DETAIL}). The drag may have landed. Press and release it to clear it."
        )

    def test_a_rejected_chord_names_the_key_and_each_modifier(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ffi, "_send", _accepting([None]))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.send_key_chord("a", ("ctrl", "shift"))
        assert str(raised.value) == (
            "the key 'a', the shift key and the ctrl key may still be held: their release "
            f"could not be posted ({_DETAIL}). The key press may have landed. Press and "
            "release them to clear them."
        )

    def test_a_chord_whose_key_up_landed_names_only_the_modifiers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The down batch lands, and the release batch lands only its first record, the key.
        monkeypatch.setattr(ffi, "_send", _accepting([None, 1]))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.send_key_chord("a", ("ctrl", "shift"))
        message = str(raised.value)
        assert message.startswith("the shift key and the ctrl key may still be held: their release")
        assert "'a'" not in message

    def test_one_held_control_reads_as_the_macos_global_release_refusal(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The model and the user read one refusal for a held control on either platform."""
        monkeypatch.setattr(ffi, "_send", _accepting([None]))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi.send_key_chord("return", ())
        assert str(raised.value) == macos_ffi._ERR_GLOBAL_RELEASE_NOT_POSTED.format(
            control="key 'return'", gesture="key press", detail=_DETAIL
        )

    def test_a_release_with_no_named_control_still_refuses(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The refusal runs while a control is held, so a missing name falls back, not raises."""
        monkeypatch.setattr(ffi, "_send", _accepting([]))
        with pytest.raises(ComputerUseUnsupported) as raised:
            ffi._send_release(["up"], controls=(), gesture="click")
        assert str(raised.value).startswith("a key or mouse button may still be held: its release")


class _User32:
    """A ``user32`` whose ``SendInput`` inserts ``inserted`` records and then sets
    ``error`` as the thread's last error (``None`` sets none), recording every call in
    order. The thread starts with a stale last error, as an earlier call leaves one."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.inserted = 2
        self.error: "int | None" = None
        self.last_error = 1234
        self.calls: "list[tuple[str, int]]" = []
        monkeypatch.setattr(ctypes, "set_last_error", self._set_last_error, raising=False)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: self.last_error, raising=False)
        monkeypatch.setattr(ffi, "_libraries", lambda: {"user32": self})

    def _set_last_error(self, value: int) -> int:
        self.calls.append(("set_last_error", value))
        self.last_error = value
        return 0

    def SendInput(self, count: int, array: Any, size: int) -> int:  # noqa: N802 (user32's name)
        self.calls.append(("SendInput", count))
        if self.error is not None:
            self.last_error = self.error
        return min(self.inserted, count)


class TestTheSendReportsItsError:
    """``_send`` returns ``(accepted, error)``: the error is this call's own, and only kept
    when the count is short."""

    _RECORDS = (ffi._key_event(0x41, 0, 0), ffi._key_event(0x41, 0, ffi.KEYEVENTF_KEYUP))

    def test_the_last_error_is_cleared_before_the_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user32 = _User32(monkeypatch)
        assert ffi._send(self._RECORDS) == (2, 0)
        assert user32.calls == [("set_last_error", 0), ("SendInput", 2)]

    def test_a_short_count_keeps_the_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        user32 = _User32(monkeypatch)
        user32.inserted, user32.error = 0, _DENIED
        assert ffi._send(self._RECORDS) == (0, _DENIED)

    def test_a_short_count_never_reports_an_earlier_calls_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user32 = _User32(monkeypatch)
        user32.inserted = 1
        assert ffi._send(self._RECORDS) == (1, 0)

    def test_a_full_count_reports_no_error_even_if_one_is_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A full count is not a failure, whatever the thread's last error says."""
        user32 = _User32(monkeypatch)
        user32.error = 87
        assert ffi._send(self._RECORDS) == (2, 0)

    def test_nothing_to_send_never_calls_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        user32 = _User32(monkeypatch)
        assert ffi._send([]) == (0, 0)
        assert user32.calls == []


def test_no_refusal_text_names_a_hook_or_a_dash(
    monkeypatch: pytest.MonkeyPatch, screen: None, reachable: list
) -> None:
    """A short count means Windows refused the input, so no text may blame a hook."""
    texts = [
        ffi._ERR_NOTHING_SENT,
        ffi._ERR_RELEASE_REJECTED,
        ffi._ACTED,
        ffi._NOT_ACTED,
        ffi._ERR_CHORD_SHORT,
        ffi._ERR_CLICK_PRESSED,
        ffi._ERR_CLICK_NOT_PRESSED,
        ffi._ERR_DRAG_NOT_PRESSED,
        ffi._ERR_DRAG_SHORT,
        windows_desktop.INPUT_DESKTOP_REASON,
        windows_desktop.UIPI_REASON,
    ]
    for counts in ([0], [1], [2], [None, 0]):
        for gesture in (
            lambda: ffi.post_mouse_click(1.0, 1.0, button="left", count=1),
            lambda: ffi.post_mouse_drag((1.0, 1.0), (5.0, 5.0), button="left"),
            lambda: ffi.send_key_chord("a", ("ctrl",)),
        ):
            monkeypatch.setattr(ffi, "_send", _accepting(counts))
            try:
                gesture()
            except ComputerUseUnsupported as exc:
                texts.append(str(exc))
    for text in texts:
        assert "hook" not in text.lower(), text
        assert "\u2014" not in text and "\u2013" not in text, text
