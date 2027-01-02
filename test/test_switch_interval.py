"""``kiro_crew.switch_interval``: the gateway's threads get the interpreter lock sooner."""

from __future__ import annotations

import ast
import logging
import sys

import pytest
import source_corpus

from kiro_crew import platform_compat, switch_interval


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Each interval the module asks for, in milliseconds. Posix, with the variable unset."""
    calls: list[float] = []
    monkeypatch.setattr(sys, "setswitchinterval", lambda seconds: calls.append(seconds * 1000))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.delenv(switch_interval.SWITCH_ENV, raising=False)
    return calls


def test_the_default_is_shorter_than_cpythons_and_set_once(asked):
    switch_interval.shorten()
    assert asked == [switch_interval.DEFAULT_MS]
    assert switch_interval.DEFAULT_MS < 5


@pytest.mark.parametrize("value, wanted", [("2.5", [2.5]), ("0", []), ("", [0.5])])
def test_the_variable_names_another_interval_or_keeps_cpythons(monkeypatch, asked, value, wanted):
    monkeypatch.setenv(switch_interval.SWITCH_ENV, value)
    switch_interval.shorten()
    assert asked == wanted


@pytest.mark.parametrize("value", ["fast", "-1", "nan", "1000.5"])
def test_a_value_that_makes_no_sense_gets_the_default_and_a_warning(
    monkeypatch, caplog, asked, value
):
    monkeypatch.setenv(switch_interval.SWITCH_ENV, value)
    with caplog.at_level(logging.WARNING, logger=switch_interval.__name__):
        switch_interval.shorten()
    assert asked == [switch_interval.DEFAULT_MS]
    assert switch_interval.SWITCH_ENV in caplog.text and value in caplog.text


@pytest.mark.parametrize("value, wanted", [("", [1.0]), ("0.2", [1.0]), ("3", [3.0]), ("0", [])])
def test_windows_gets_at_least_one_whole_millisecond(monkeypatch, asked, value, wanted):
    """CPython waits there for whole milliseconds, so less than one is a thread that spins."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setenv(switch_interval.SWITCH_ENV, value)
    switch_interval.shorten()
    assert asked == wanted


def test_the_interpreter_keeps_what_was_asked_for(monkeypatch):
    """With the real call: the per-test guard puts this worker's interval back."""
    monkeypatch.setenv(switch_interval.SWITCH_ENV, "1.5")
    switch_interval.shorten()
    assert sys.getswitchinterval() == pytest.approx(0.0015)


def test_only_the_gateway_s_start_shortens_it():
    """A tool, a child or an import that set it would change a process it does not own."""
    setters, callers = set(), set()
    for path, _text, tree in source_corpus.parsed_candidates(
        require_any=("setswitchinterval", "switch_interval")
    ):
        name = path.relative_to(source_corpus.src_root()).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "setswitchinterval":
                setters.add(name)
            elif isinstance(node, ast.ImportFrom) and node.module == "kiro_crew.switch_interval":
                callers.add(name)
    assert setters == {"switch_interval.py"}
    assert callers == {"gateway_entry.py"}


_WAIT, _SHORT, _CALM, _HOLD = 3.0, 1.5, 1.0, switch_interval._HOLD_READINGS


@pytest.mark.parametrize("granted", [True, False])
@pytest.mark.parametrize(
    "readings, calls",
    [
        ([(_WAIT, 2), (_CALM, 2)] * _HOLD, []),
        ([(_WAIT, _HOLD), (_CALM, _HOLD - 1)], [True]),
        ([(_WAIT, 3), (_CALM, 3 * _HOLD)], [True, False]),
        ([(_WAIT, 3), (_CALM, _HOLD), (_WAIT, 3)], [True, False, True]),
        ([(_SHORT, _HOLD)], []),
        ([(_WAIT, 3), (_SHORT, 3 * _HOLD)], [True]),
    ],
)
def test_the_fine_tick_is_held_while_threads_wait(
    monkeypatch: pytest.MonkeyPatch, readings: list, calls: list[bool], granted: bool
) -> None:
    got: list[bool] = []
    tick = lambda begin: got.append(begin) or granted  # noqa: E731
    monkeypatch.setattr(platform_compat, "fine_timer_tick", tick)
    timer = switch_interval.FineTimer()
    for ms, times in readings:
        for _ in range(times):
            timer.waited(ms)
    assert got == (calls if granted else [begin for begin in calls if begin])
    timer.close()
    timer.close()
    assert got.count(False) == (got.count(True) if granted else 0)


def test_only_windows_with_a_shorter_interval_has_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def has_one(windows: bool, interval: str) -> bool:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        monkeypatch.setenv(switch_interval.SWITCH_ENV, interval)
        return switch_interval.fine_timer() is not None

    assert (has_one(True, ""), has_one(True, "0"), has_one(False, "")) == (True, False, False)


def test_windows_is_asked_for_the_tick_and_gets_it_back(monkeypatch: pytest.MonkeyPatch) -> None:
    answer, calls = 0, []

    class WinMM:
        timeBeginPeriod = staticmethod(lambda ms: calls.append(ms) or answer)
        timeEndPeriod = staticmethod(lambda ms: calls.append(-ms) or answer)

    library = WinMM
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr("ctypes.WinDLL", lambda _name: library, raising=False)
    assert platform_compat.fine_timer_tick(True) and platform_compat.fine_timer_tick(False)
    assert calls == [1, -1]
    answer = 97  # TIMERR_NOCANDO
    assert not platform_compat.fine_timer_tick(True)
    library = None
    assert not platform_compat.fine_timer_tick(True)


def test_this_host_grants_the_tick_on_windows_only() -> None:
    assert platform_compat.fine_timer_tick(True) is platform_compat.IS_WINDOWS
    assert platform_compat.fine_timer_tick(False) is platform_compat.IS_WINDOWS
