"""The board folds the Windows home's 8.3 short spelling like its long one.

Windows names a long profile folder twice: ``alexandra.smith`` and ``ALEXAN~1``.
A path derived from ``%TEMP%`` can carry the short one, and its first six
characters are the login. Simulated here with ``ntpath`` (the scrub is lexical);
``GetShortPathNameW`` is stubbed.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
import test_slack_code_channel_board as suite
import test_slack_code_channel_board_live as live

from kiro_crew import platform_compat
from kiro_crew.slack.code_channels.board import model, source

# The board suite's autouse fixtures a board read needs, bound here so they apply.
_no_sandbox = suite._no_sandbox
_feature_on = suite._feature_on
_surface_store = suite._surface_store

_LONG = "C:\\Users\\alexandra.smith"
_SHORT = "C:\\Users\\ALEXAN~1"
#: A profile folder that is a junction to a target with another name.
_TARGET = "D:\\Profiles\\alexandra.smith.corp"
_TARGET_SHORT = "D:\\Profiles\\ALEXAN~2"

_SHORT_OF = {_LONG: _SHORT, _TARGET: _TARGET_SHORT}


@pytest.fixture(autouse=True)
def _windows_home(_floor_monkeypatch):
    patch = _floor_monkeypatch
    patch.setattr(model.os.path, "expanduser", lambda p: _LONG if p == "~" else p)
    patch.setattr(model.os.path, "realpath", lambda p: p)
    patch.setattr(model, "_home_token", lambda os_name=None: "~")
    patch.setattr(model, "_host_names", lambda: ("test-host.example", "test-host"))
    patch.setattr(platform_compat, "short_path_name", lambda p: _SHORT_OF.get(p, ""))


def _step(command: str) -> str:
    return model.step_text(
        model.Activity(tool_kind="execute", tool_input=json.dumps({"command": command}))
    )


@pytest.mark.parametrize(
    ("command", "want"),
    [
        (f"cd {_SHORT}", "Running cd ~"),
        (f"cd {_LONG}", "Running cd ~"),
        (f"type {_SHORT}\\notes.txt", "Running type ~\\…\\notes.txt"),
        # A device prefix is shown as the long home's is: a bare ``…``.
        (f"dir \\\\?\\{_SHORT}", "Running dir …"),
    ],
)
def test_the_short_home_is_shown_as_the_home_token(command, want):
    step = _step(command)
    assert step == want, step
    assert "ALEXAN" not in step.upper(), step


def test_a_bare_short_home_name_is_never_shown():
    step = _step("dir ALEXAN~1")
    assert "ALEXAN" not in step.upper(), step


def test_the_short_spelling_of_the_resolved_home_is_folded_too(_floor_monkeypatch):
    # ``isabs`` too: a POSIX host reads a drive path as relative and skips ``realpath``.
    isabs = model.os.path.isabs
    _floor_monkeypatch.setattr(model.os.path, "isabs", lambda p: p == _LONG or isabs(p))
    _floor_monkeypatch.setattr(model.os.path, "realpath", lambda p: _TARGET if p == _LONG else p)
    assert _step(f"cd {_TARGET_SHORT}") == "Running cd ~"


def test_the_volume_is_asked_once_per_home(_floor_monkeypatch):
    asked: list[str] = []

    def short_path_name(path: str) -> str:
        asked.append(path)
        return _SHORT_OF.get(path, "")

    _floor_monkeypatch.setattr(platform_compat, "short_path_name", short_path_name)
    for _ in range(3):
        assert _step(f"cd {_SHORT}") == "Running cd ~"
    assert asked == [_LONG]


def test_a_failed_lookup_is_asked_again_on_the_next_board_read(_floor_monkeypatch):
    # The profile volume is away: no short spelling, and a bare token leaks.
    _floor_monkeypatch.setattr(platform_compat, "short_path_name", lambda p: "")
    assert "ALEXAN" in _step("dir ALEXAN~1").upper()
    # It is back: the board read's refresh asks again, and the step folds.
    _floor_monkeypatch.setattr(platform_compat, "short_path_name", lambda p: _SHORT_OF.get(p, ""))
    model.refresh_home_spellings()
    assert _step(f"cd {_SHORT}") == "Running cd ~"


def test_no_short_spelling_leaves_the_board_as_before(_floor_monkeypatch):
    _floor_monkeypatch.setattr(platform_compat, "short_path_name", lambda p: "")
    assert _step(f"cd {_LONG}") == "Running cd ~"


def test_the_short_spelling_lookup_runs_off_the_event_loop(_floor_monkeypatch):
    """``GetShortPathNameW`` asks the volume: the board read warms it in a thread."""
    threads: list[int] = []

    def short_path_name(path: str) -> str:
        threads.append(threading.get_ident())
        return _SHORT_OF.get(path, "")

    _floor_monkeypatch.setattr(platform_compat, "short_path_name", short_path_name)
    source.set_scope_predicate(lambda state, binding: True)
    item = suite._Item(
        "it_00000001",
        status="progress",
        summary=f"ran the tests in {_SHORT}",
        worker_session_key="chat-w1",
        created_at="2026-10-23T19:00:00Z",
    )
    source.set_records_reader(
        suite._reader(lambda key: (SimpleNamespace(goal="g", round=1), [item]))
    )

    async def go():
        await source.read_board(
            live._Slots(**{"chat-w1": live._live_slot("chat-w1")}), suite._binding()
        )
        return threading.get_ident()

    loop_thread = asyncio.run(go())
    assert threads and loop_thread not in threads
