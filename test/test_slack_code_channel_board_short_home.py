"""The board folds the Windows home's 8.3 short spelling like its long one (#62577).

Windows names a long profile folder twice: ``alexandra.smith`` and ``ALEXAN~1``.
A path derived from ``%TEMP%`` can carry the short one, and its first six
characters are the login. Simulated here with ``ntpath`` (the scrub is lexical);
``GetShortPathNameW`` is stubbed.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import platform_compat
from kiro_crew.slack.code_channels.board import model

_LONG = "C:\\Users\\alexandra.smith"
_SHORT = "C:\\Users\\ALEXAN~1"


@pytest.fixture(autouse=True)
def _windows_home(monkeypatch):
    monkeypatch.setattr(model.os.path, "expanduser", lambda p: _LONG if p == "~" else p)
    monkeypatch.setattr(model.os.path, "realpath", lambda p: p)
    monkeypatch.setattr(model, "_home_token", lambda os_name=None: "~")
    monkeypatch.setattr(model, "_host_names", lambda: ("test-host.example", "test-host"))
    monkeypatch.setattr(platform_compat, "short_path_name", lambda p: _SHORT if p == _LONG else "")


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


def test_no_short_spelling_leaves_the_board_as_before(monkeypatch):
    monkeypatch.setattr(platform_compat, "short_path_name", lambda p: "")
    assert _step(f"cd {_LONG}") == "Running cd ~"
