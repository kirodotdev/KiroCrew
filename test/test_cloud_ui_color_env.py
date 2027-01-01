"""The cloud UI's terminal decisions: ``TERM=dumb`` is plain text, an empty ``NO_COLOR`` is unset.

``ui._ENABLE_COLOR`` is bound at import, so each case loads a private copy of
the module (``load_private_copy``) under the case's environment, with stdout
reported as a terminal that renders escapes.
"""

from __future__ import annotations

from types import ModuleType

import pytest

from kiro_crew import platform_compat
from kiro_crew.cloud import ui
from kiro_crew.testing.module_table import load_private_copy


def _fresh_ui(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return load_private_copy(ui.__name__, "_cloud_ui_color_probe", monkeypatch)


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, True),
        ({"NO_COLOR": ""}, True),
        ({"NO_COLOR": "1"}, False),
        ({"TERM": "dumb"}, False),
        ({"TERM": "xterm-256color"}, True),
    ],
)
def test_color_follows_no_color_and_term(env, expected, monkeypatch):
    for name in ("NO_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(platform_compat, "stdout_renders_escapes", lambda: True)
    assert _fresh_ui(monkeypatch)._ENABLE_COLOR is expected


class _Tty:
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(("term", "expected"), [("dumb", False), ("xterm-256color", True)])
def test_the_cursor_menu_is_off_on_a_dumb_terminal(term, expected, monkeypatch):
    monkeypatch.setenv("TERM", term)
    monkeypatch.setattr("os.name", "posix")
    monkeypatch.setattr("sys.stdin", _Tty())
    monkeypatch.setattr("sys.stdout", _Tty())
    assert ui._supports_cursor_menu() is expected
