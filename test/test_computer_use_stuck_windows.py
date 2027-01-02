"""``computer_use.stuck_windows``: one gate per window, held while a call into it runs.

Platform-free, so it runs on every host. The threshold is driven by a manual clock
installed on the module's own ``time`` binding, and every call that "hangs" blocks on an
``Event`` the test owns and releases, so no test waits on the clock and every wait is
bounded by ``default_timeout``.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Iterator

import pytest

from kiro_crew.computer_use import effect, stuck_windows
from kiro_crew.computer_use.backend import run_guarded
from kiro_crew.computer_use.types import ComputerUseError, DriverResult
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout

_WINDOW = 0x1A0
_OTHER = 0x2B0
_EM_DASH = "\u2014"
_SKILL = Path(stuck_windows.__file__).resolve().parents[1] / "builtin_skills" / "computer-use"


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    clock = ManualClock(monotonic_start=100.0)
    clock.install(monkeypatch, stuck_windows)
    return clock


@pytest.fixture
def entries() -> Iterator[list[stuck_windows.Entry]]:
    """The test's held entries, every one left when it ends."""
    held: list[stuck_windows.Entry] = []
    try:
        yield held
    finally:
        for entry in held:
            stuck_windows.leave(entry)


def _enter(entries: list[stuck_windows.Entry], key: int = _WINDOW) -> stuck_windows.Entry:
    entry = stuck_windows.enter(key)
    assert entry is not None, f"a call into window {key:#x} was refused"
    entries.append(entry)
    return entry


class TestAnEntryIsHeldWhileItsCallRuns:
    def test_it_is_held_until_it_leaves_and_leaving_twice_is_safe(self, clock, entries) -> None:
        entry = _enter(entries)
        assert stuck_windows._held[_WINDOW] == [entry]
        stuck_windows.leave(entry)
        assert _WINDOW not in stuck_windows._held
        stuck_windows.leave(entry)
        assert _WINDOW not in stuck_windows._held

    def test_a_healthy_concurrent_call_into_the_same_window_is_admitted(
        self, clock, entries
    ) -> None:
        """Two sessions reading one window at once is ordinary, not a hang."""
        first = _enter(entries)
        clock.advance(stuck_windows.STUCK_AFTER_SECS / 2)
        second = _enter(entries)
        assert stuck_windows._held[_WINDOW] == [first, second]

    def test_another_window_is_never_refused_for_this_one(self, clock, entries) -> None:
        stuck_windows.give_up(_enter(entries))
        clock.advance(stuck_windows.STUCK_AFTER_SECS)
        _enter(entries, _OTHER)


class TestTheThreshold:
    def test_a_call_held_for_the_threshold_refuses_the_next_one(self, clock, entries) -> None:
        first = _enter(entries)
        clock.advance(stuck_windows.STUCK_AFTER_SECS - 0.5)
        stuck_windows.leave(_enter(entries))
        clock.advance(0.5)
        assert stuck_windows.enter(_WINDOW) is None
        assert stuck_windows._held[_WINDOW] == [first], "a refused call left an entry"

    def test_there_is_no_cooldown_once_the_stuck_call_returns(self, clock, entries) -> None:
        first = _enter(entries)
        clock.advance(stuck_windows.STUCK_AFTER_SECS * 3)
        assert stuck_windows.enter(_WINDOW) is None
        stuck_windows.leave(first)
        _enter(entries)

    def test_the_threshold_matches_the_bounds_that_end_a_call(self) -> None:
        """The threshold is the bound that ends one call: a UIA call or a capture."""
        from kiro_crew.computer_use import capture_bound, windows_ffi

        assert stuck_windows.STUCK_AFTER_SECS == capture_bound.CAPTURE_DEADLINE_SECS
        assert stuck_windows.STUCK_AFTER_SECS * 1000 == windows_ffi.UIA_TRANSACTION_TIMEOUT_MS


class TestAWindowThatHasJustAnswered:
    def test_the_time_of_its_calls_starts_again(self, clock, entries) -> None:
        _enter(entries)
        clock.advance(stuck_windows.STUCK_AFTER_SECS)
        stuck_windows.answered(_WINDOW)
        clock.advance(stuck_windows.STUCK_AFTER_SECS - 0.5)
        stuck_windows.leave(_enter(entries))
        clock.advance(0.5)
        assert stuck_windows.enter(_WINDOW) is None, "it has not answered since"

    def test_a_call_of_another_thread_is_not_let_off_with_it(self, clock, entries) -> None:
        """That one may still be stuck, though this thread's call was answered."""
        other = threading.Thread(target=_enter, args=(entries,))
        other.start()
        other.join(default_timeout())
        assert len(entries) == 1
        _enter(entries)
        clock.advance(stuck_windows.STUCK_AFTER_SECS)
        stuck_windows.answered(_WINDOW)
        assert stuck_windows.enter(_WINDOW) is None

    def test_nor_is_a_call_that_was_given_up_or_another_window(self, clock, entries) -> None:
        stuck_windows.give_up(_enter(entries))
        _enter(entries, _OTHER)
        clock.advance(stuck_windows.STUCK_AFTER_SECS)
        stuck_windows.answered(_WINDOW)
        assert stuck_windows.enter(_WINDOW) is None
        assert stuck_windows.enter(_OTHER) is None


class TestAGivenUpCall:
    def test_it_refuses_the_next_call_at_once(self, clock, entries) -> None:
        stuck_windows.give_up(_enter(entries))
        assert stuck_windows.enter(_WINDOW) is None

    def test_the_window_takes_calls_again_once_it_returns(self, clock, entries) -> None:
        first = _enter(entries)
        stuck_windows.give_up(first)
        stuck_windows.leave(first)
        _enter(entries)

    def test_giving_up_an_entry_that_already_left_marks_nothing(self, clock, entries) -> None:
        """The capture's worker can return between the deadline and the give-up."""
        first = _enter(entries)
        stuck_windows.leave(first)
        stuck_windows.give_up(first)
        assert _WINDOW not in stuck_windows._held
        _enter(entries)


class TestHold:
    def test_it_refuses_before_the_block_runs_in_the_one_text(self, clock, entries) -> None:
        stuck_windows.give_up(_enter(entries))
        ran: list[int] = []
        with pytest.raises(stuck_windows.WindowNotResponding) as raised:
            with stuck_windows.hold(_WINDOW, "calc.exe"):
                ran.append(1)
        assert ran == []
        assert str(raised.value) == stuck_windows.ERR_NOT_RESPONDING.format(app="calc.exe")

    def test_it_leaves_its_entry_on_every_path(self, clock) -> None:
        with stuck_windows.hold(_WINDOW, "calc.exe"):
            assert len(stuck_windows._held[_WINDOW]) == 1
        assert _WINDOW not in stuck_windows._held
        with pytest.raises(OSError):
            with stuck_windows.hold(_WINDOW, "calc.exe"):
                raise OSError("the call failed")
        assert _WINDOW not in stuck_windows._held

    def test_a_retry_while_a_call_is_stuck_on_another_thread_is_refused_at_once(
        self, clock
    ) -> None:
        """The shape of a model retrying a hung window: the first call parks its
        worker inside the window, and the retry must not park a second one."""
        inside = threading.Event()
        release = threading.Event()
        failures: list[BaseException] = []

        def stuck_call() -> None:
            try:
                with stuck_windows.hold(_WINDOW, "calc.exe"):
                    inside.set()
                    assert release.wait(default_timeout()), "the test never released the call"
            except BaseException as exc:  # reported on the test's thread
                failures.append(exc)

        worker = threading.Thread(target=stuck_call)
        worker.start()
        try:
            assert inside.wait(default_timeout()), "the first call never started"
            clock.advance(stuck_windows.STUCK_AFTER_SECS)
            retried: list[int] = []
            with pytest.raises(stuck_windows.WindowNotResponding):
                with stuck_windows.hold(_WINDOW, "calc.exe"):
                    retried.append(1)
            assert retried == []
        finally:
            release.set()
            worker.join(default_timeout())
        assert not worker.is_alive() and failures == []
        with stuck_windows.hold(_WINDOW, "calc.exe"):
            pass


class TestTheRefusal:
    def test_it_passes_the_driver_seam_verbatim(self) -> None:
        def run() -> DriverResult:
            raise stuck_windows.not_responding("calc.exe")

        result = run_guarded("snapshot", run)
        assert result.ok is False
        assert result.text == stuck_windows.ERR_NOT_RESPONDING.format(app="calc.exe")
        assert isinstance(stuck_windows.not_responding("x"), ComputerUseError)

    def test_it_says_nothing_was_sent_and_names_no_other_route(self) -> None:
        text = stuck_windows.ERR_NOT_RESPONDING.format(app="calc.exe")
        assert text.startswith("calc.exe is not responding")
        assert "nothing was sent" in text
        assert "tell the user" in text
        assert _EM_DASH not in text
        folded = text.casefold()
        for route in ("global", "click_method", "computer_click", "pointer", "cursor"):
            assert route not in folded, route
        for phrase in (effect.EFFECT_PREFIX, effect.COULD_NOT_CONFIRM, *effect.REASONS):
            assert phrase.casefold() not in folded, phrase

    def test_a_window_with_no_name_still_reads(self) -> None:
        assert str(stuck_windows.not_responding("")).startswith("the app is not responding")


def test_the_refusals_reference_quotes_the_refusal_and_its_remedy() -> None:
    """The skill sends the model to this table before it retries any refusal."""
    head = stuck_windows.ERR_NOT_RESPONDING.split(".")[0].replace("{app}", "…")
    rows = [
        line
        for line in (_SKILL / "references" / "refusals.md").read_text(encoding="utf-8").splitlines()
        if line.startswith(f"| `{head}`")
    ]
    assert len(rows) == 1, rows
    assert "tell the user" in rows[0]
    assert 'never switch to `click_method: "global"`' in rows[0]
