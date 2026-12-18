"""What can still bring a window forward: the code's facts and what each reader is told.

A default action is delivered in the background, but a window can still come in
front of the user's: a launched app can come forward as it starts, an app can bring
itself forward while it handles an action, and on Windows a ``SetValue`` into a WPF,
XAML or Chromium host can do the same while it sends no keystroke. The model reads the MCP
instructions, the launch tool description and the skill; the user reads the guide;
a maintainer reads the spec. Each test pins a runtime fact next to the words those
readers get, so a change that makes the fact false fails here until the words
change with it, and a reader promised a window that never comes forward fails too.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path

from skill_script_helpers import skill_text

from kiro_crew import mcp_computer
from kiro_crew.computer_use import (
    snapshot_windows,
    windows_driver,
    windows_ffi,
)
from kiro_crew.computer_use.types import (
    CLICK_METHOD_GLOBAL,
    POINTER_MOVING_METHODS,
    TOOL_LAUNCH_APP,
    AppRef,
    ElementRec,
)
from kiro_crew.computer_use.windows_driver import WindowsBackend
from kiro_crew.mcp_instructions import COMPUTER

_ROOT = Path(__file__).resolve().parents[1]
_SKILL = _ROOT / "src/kiro_crew/builtin_skills/computer-use/SKILL.md"
_GUIDE = _ROOT / "src/kiro_crew/docs/computer-use.md"
_SPEC = _ROOT / "docs/system-specs/modules/computer-use.md"


def _flat(text: str) -> str:
    """One line with Markdown bold removed, so a clause is matched across wrapping."""
    return " ".join(text.replace("**", "").split())


def _require(label: str, text: str, *patterns: str) -> None:
    flat = _flat(text)
    for pattern in patterns:
        assert re.search(pattern, flat, re.IGNORECASE), f"{label} is missing: {pattern}"


def _section(text: str, heading: str) -> str:
    """The body of one ``## `` or ``### `` section, up to the next heading of any level."""
    body = text.split(heading, 1)[1]
    return re.split(r"\n#{2,3} ", body, maxsplit=1)[0]


def _launch_description() -> str:
    (entry,) = [t for t in mcp_computer._tool_definitions() if t["name"] == TOOL_LAUNCH_APP]
    return entry["description"]


def _skill() -> str:
    return skill_text(_SKILL)


def _guide() -> str:
    return _GUIDE.read_text(encoding="utf-8")


def _spec() -> str:
    return _SPEC.read_text(encoding="utf-8")


class TestALaunchedAppCanStillComeForward:
    """A launch asks for no foreground, but the app can still come forward.

    The argvs are pinned in ``test_computer_use_launch_behind``: ``open -g`` and the
    Windows ``STARTUPINFO``.
    """

    def test_every_reader_is_told(self) -> None:
        _require(
            "the launch tool description",
            _launch_description(),
            r"The app can still come forward as it opens",
        )
        clause = r"an app `computer_launch_app` opens can come forward as it starts"
        _require("the MCP instructions", COMPUTER, clause)
        _require("the skill", _skill(), clause)
        guide = _guide()
        _require(
            "the guide's macOS section",
            _section(guide, "## macOS"),
            r"or as it finishes starting when the agent opens it",
            r"Some apps still bring themselves to the front as they finish starting",
        )
        _require(
            "the guide's Windows section",
            _section(guide, "## Windows"),
            r"an app the agent opens can take the front",
        )
        _require(
            "the spec's launch section",
            _section(_spec(), "### A launch is confirmed by finding the WINDOW"),
            r"a Windows launch asks for its first window without activation",
            r"On either OS the app can still bring itself forward once it runs, and a Windows "
            r"window still opens on top",
        )


def test_every_reader_is_told_an_app_can_bring_itself_forward() -> None:
    clause = r"an app can bring itself forward while it handles an action"
    _require("the MCP instructions", COMPUTER, clause)
    _require("the skill", _skill(), clause)
    _require("the guide's macOS section", _section(_guide(), "## macOS"), clause)
    _require(
        "the spec's residuals",
        _section(_spec(), "### Other accepted residuals"),
        r"Background delivery does not keep a window behind the operator's",
        clause,
    )


class TestWindowsSetValueSendsNoKeysButAWindowCanStillComeForward:
    _APP = AppRef(name="target", pid=99, bundle_id="target.exe", window_id=0x2222, window_title="T")
    _REC = ElementRec(index=3, role="Edit", title="Name")

    def test_set_value_sends_no_keys_and_asks_for_no_focus(self, monkeypatch) -> None:
        sent: list[str] = []

        @contextmanager
        def addressed(app, rec, req, *, for_write: bool = False):
            yield object()

        def must_not_run(name: str):
            def call(*args, **kwargs):
                sent.append(name)
                return windows_ffi.S_OK

            return call

        monkeypatch.setattr(snapshot_windows, "addressed", addressed)
        monkeypatch.setattr(
            windows_ffi, "set_element_value", lambda element, value: windows_ffi.S_OK
        )
        for name in ("set_element_focus", "send_text", "send_key_chord"):
            monkeypatch.setattr(windows_ffi, name, must_not_run(name))

        result = WindowsBackend().set_value(self._APP, self._REC, "hello")

        assert result.ok is True, result.text
        assert sent == []

    def test_every_reader_is_told(self) -> None:
        clause = (
            r"on Windows,? `computer_set_value` sends no keys,? but (may still bring )?"
            r"WPF, XAML and Chromium windows (may still come )?forward"
        )
        _require("the MCP instructions", COMPUTER, clause)
        _require("the skill", _skill(), clause)
        _require(
            "the guide's Windows section",
            _section(_guide(), "## Windows"),
            r"Browsers and apps built with WPF or XAML can also come forward when the agent "
            r"sets a value in them",
            r"setting a value sends no keystrokes",
        )
        _require(
            "the spec's Windows driver section",
            _section(_spec(), "### The Windows driver"),
            r"WPF, XAML and Chromium hosts during `SetValue`",
            r"`SetValue` still sends no keystroke",
        )
        _require(
            "the Windows driver's set_value docstring",
            WindowsBackend.set_value.__doc__ or "",
            r"it sends no keystroke",
            r"WPF, XAML and Chromium hosts can bring their own window forward",
        )

    def test_the_skill_prefers_set_value_for_a_whole_value(self) -> None:
        _require(
            "the skill's action table",
            _skill(),
            r"`computer_set_value\(app, element_index, value\)` \| replace a field's whole "
            r"contents in one step\. Prefer it to typing whenever you mean the field's "
            r"whole value: it sends no keys",
        )


def test_cursor_motion_states_one_rule_it_draws_only_before_a_global_gesture() -> None:
    # The overlay seam in ``tools._perform`` fires only when the request moves the
    # pointer, and only ``global`` does.
    assert POINTER_MOVING_METHODS == frozenset({CLICK_METHOD_GLOBAL})
    section = _section(_spec(), "## Cursor Motion: a real desktop overlay, cosmetic only")
    _require(
        "the spec's Cursor Motion section",
        section,
        r'It draws only before a `click_method: "global"` click or drag',
        r"an `accessibility`, `app_post` or `sky_click` click shows nothing",
    )
    assert "decorate an `app_post` click" not in _flat(section)
    _require(
        "the skill",
        _skill(),
        r"Cursor Motion\" overlay that draws a moving cursor on their real desktop "
        r"before a `global` click or drag",
    )


def test_no_reader_is_promised_a_window_that_never_comes_forward() -> None:
    promises = {
        "the MCP instructions": (COMPUTER, "the window is not raised"),
        "the skill": (_skill(), "delivered without raising the window"),
        "the guide": (_guide(), "you can keep working while the agent drives"),
        "the spec's Windows row": (_spec(), "move neither the pointer nor focus"),
        "the spec's Windows driver section": (
            _spec(),
            "has no effect outside the control it names",
        ),
        "the Windows driver module": (
            windows_driver.__doc__ or "",
            "has no effect outside the control it names",
        ),
        "the Windows driver's set_value": (
            WindowsBackend.set_value.__doc__ or "",
            "the only text route with no side effect",
        ),
    }
    broken = [reader for reader, (text, promise) in promises.items() if promise in _flat(text)]
    assert not broken, broken
