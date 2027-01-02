"""A line break, a tab or a space at the start or end of a typed text is not lost unsaid.

The tool servers trimmed every string argument, so "\\nSunscreen" went into a list as "Sunscreen"
and the answer said nothing of it. Now a text arrives as it was given. Only a field of one line
gets none, since a typed one can send there, and the answer says so.
"""

from __future__ import annotations

import contextlib
import importlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from computer_use_snapshot_macos_helpers import fakes_fixture  # noqa: F401 -- requested by name
from test_computer_use_allowed_apps_dispatch import (  # noqa: F401 -- fixtures by name
    _call,
    keystone,
    register,
)
from test_computer_use_ffi import _Fakes
from test_computer_use_linux_driver import ACTION, ENTRY, calc_objects, make_desk
from test_computer_use_macos_fast_press import _APP, _posts
from test_computer_use_macos_press_timeout import _PRESS_LADDER, _button

from conftest import requires_symlinks
from kiro_crew import mcp_computer
from kiro_crew.computer_use import cli, effect, keymap, macos_driver, policy, windows_driver
from kiro_crew.computer_use.desktop_agent import moves
from kiro_crew.computer_use.types import (
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    AppRef,
    ComputerUseError,
    DriverResult,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend

pytestmark = [
    pytest.mark.usefixtures("fresh_darwin_libc_handles"),
    pytest.mark.xdist_group("computer_use_launch"),
]

LEFT_OUT = (
    ", without the line break or tab at its start or end, because this field takes one line. "
    "To press Enter or Tab there, use computer_press_key with 'return' or 'tab', or click the "
    "control for it where keys are refused"
)
SPACES = ". This field takes one line, so each line break or tab inside the text became a space"
#: ``ATSPI_STATE_SINGLE_LINE``.
SINGLE_LINE = 26

EDGES = ["\nSunscreen", "Sunscreen\n", " and more", "\tx\t", "\n"]


@pytest.mark.parametrize("text", EDGES)
@pytest.mark.parametrize(
    ("tool", "field"), [(TOOL_TYPE_TEXT, "text"), (TOOL_SET_VALUE, "value")], ids=["type", "set"]
)
def test_the_text_reaches_the_driver_as_it_was_given(
    register: Any, tool: str, field: str, text: str  # noqa: F811
) -> None:
    fake = register(FakeComputerUseBackend())
    app = FAKE_FILES_APP.name
    tree = _call("computer_get_state", {"app": app})
    index = _field(tree)
    given = mcp_computer._validate_args(tool, {"app": app, "element_index": index, field: text})
    answer = _call(tool, given)
    assert not answer.startswith("Error"), answer
    [sent] = [args[field] for name, args in fake.calls if name == tool.removeprefix("computer_")]
    assert sent == text


def _rules() -> Any:
    return importlib.import_module("kiro_crew.computer_use.line_breaks")


def _field(tree: str) -> int:
    """The index of the first plain text field in a rendered *tree*."""
    row = next(line for line in tree.splitlines() if "textfield" in line and "secure" not in line)
    return int("".join(ch for ch in row.split()[0] if ch.isdigit()))


def test_a_carriage_return_is_typed_as_a_line_break() -> None:
    """Some apps take a typed U+000D as Enter, and two characters would be two breaks."""
    assert _rules().typed("a\r\nb\rc\n") == "a\nb\nc\n"


def test_the_text_is_judged_without_its_edges(
    register: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A rule that begins with ``^`` matches what it matched before."""
    fake, seen = register(FakeComputerUseBackend()), []
    monkeypatch.setattr(
        policy, "check_input_target", lambda _a, _r, text, *_b, **_k: seen.append(text)
    )
    tree = _call("computer_get_state", {"app": FAKE_FILES_APP.name})
    args = {"app": FAKE_FILES_APP.name, "element_index": _field(tree), "text": "\n rm x\n"}
    _call(TOOL_TYPE_TEXT, args)
    assert seen == ["rm x"]
    assert fake.calls


@pytest.mark.parametrize(
    ("text", "kept", "note"),
    [
        ("milk", "milk", ""),
        (" milk ", " milk ", ""),
        ("milk\n", "milk", LEFT_OUT),
        ("\tmilk", "milk", LEFT_OUT),
        ("milk\n ", "milk ", LEFT_OUT),
        ("a\nb", "a b", SPACES),
        ("a\r\nb\tc\n", "a b c", LEFT_OUT + SPACES),
        ("", "", ""),
    ],
)
def test_what_a_field_of_one_line_gets(text: str, kept: str, note: str) -> None:
    assert _rules().for_one_line(text, 3) == (kept, note)


def _typed(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    text: str,
    app: AppRef = _APP,
    writable: bool = True,
) -> DriverResult:
    rec, handle = _button(fakes, _PRESS_LADDER)
    fakes.ax.attrs[(handle, "AXRole")] = fakes.new_string(role)
    fakes.ax.settable[(handle, "AXValue")] = writable
    monkeypatch.setattr(macos_driver.macos_ffi, "ax_set_true", lambda *_a: 0)
    monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: False)
    return macos_driver.MacOSBackend().type_text(app, replace(rec, role=role), text)


def _sent(monkeypatch: pytest.MonkeyPatch) -> "list[tuple[str, bool]]":
    """Each text that goes out by keys, and whether its breaks go as Option+Return."""
    sent: list[tuple[str, bool]] = []
    post = macos_driver.macos_ffi.post_text
    monkeypatch.setattr(
        macos_driver.macos_ffi,
        "post_text",
        lambda pid, text, **k: sent.append((text, bool(k.get("soft_breaks"))))
        or post(pid, text, **k),
    )
    return sent


def test_on_macos_a_text_area_gets_every_break(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: SURFACE_NATIVE)
    result = _typed(fakes, monkeypatch, "AXTextArea", "\nmilk\n")
    assert result.ok and "typed 6 character(s)" in result.text
    assert len(_posts(fakes)) == 12
    assert "one line" not in result.text


@pytest.mark.parametrize("role", ["AXTextField", "AXComboBox"])
def test_on_macos_a_field_of_one_line_does_not_get_the_last_break_and_says_so(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, role: str  # noqa: F811
) -> None:
    result = _typed(fakes, monkeypatch, role, "milk\n")
    assert result.ok and "typed 4 character(s)" in result.text
    assert len(_posts(fakes)) == 8
    assert LEFT_OUT in result.text and "computer_press_key" in result.text


def test_on_macos_no_break_is_ever_sent_to_a_field_of_one_line(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A typed U+000A counts as Return there: "te", a break and "a" sent the first half."""
    sent: list[str] = []
    post = macos_driver.macos_ffi.post_text
    monkeypatch.setattr(
        macos_driver.macos_ffi,
        "post_text",
        lambda pid, text, **k: sent.append(text) or post(pid, text, **k),
    )
    result = _typed(fakes, monkeypatch, "AXTextField", "te\na")
    assert result.ok and SPACES in result.text and LEFT_OUT not in result.text
    assert sent == ["te a"]


@pytest.mark.parametrize(
    ("surface", "soft"),
    [(SURFACE_NATIVE, True), (SURFACE_DOCUMENT, False)],
    ids=["an app's own view", "a document"],
)
def test_on_macos_a_break_is_option_return_where_the_character_could_send(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, surface: Any, soft: bool  # noqa: F811
) -> None:
    """A text view that sends on Return takes U+000A as that key, and Option+Return as a new line."""
    monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: surface)
    keys: list[tuple[int, int]] = []
    make = macos_driver.macos_ffi._key_event
    monkeypatch.setattr(
        macos_driver.macos_ffi,
        "_key_event",
        lambda libs, code, down, flags, *u: keys.append((code, flags))
        or make(libs, code, down, flags, *u),
    )
    result = _typed(fakes, monkeypatch, "AXTextArea", "a\n")
    assert result.ok and "typed 2 character(s)" in result.text
    returned = (keymap.KEYCODES["return"], keymap.FLAG_ALTERNATE)
    assert keys == [(0, 0)] * 2 + [returned if soft else (0, 0)] * 2


@pytest.mark.parametrize("surface", [SURFACE_DOCUMENT, SURFACE_NATIVE, SURFACE_WEB, None])
@pytest.mark.parametrize(
    ("name", "bundle_id"),
    [("Terminal", "com.apple.Terminal"), ("Terminale", "com.apple.Terminal"), ("iTerm2", "")],
)
def test_on_macos_a_terminal_does_not_run_a_command_for_a_break_at_its_end(
    fakes: _Fakes,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    bundle_id: str,
    surface: Any,
) -> None:
    """Main sent none there, since the servers trimmed it. One inside goes out as it did."""
    monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: surface)
    sent, rules = _sent(monkeypatch), _rules()
    app = replace(_APP, name=name, bundle_id=bundle_id)
    result = _typed(fakes, monkeypatch, "AXTextArea", "ls\n", app)
    assert result.ok and "typed 2 character(s)" in result.text
    assert rules.WHY_TERMINAL in result.text and "computer_press_key" in result.text
    assert rules.NOTE_AS_CHARACTERS not in result.text
    result = _typed(fakes, monkeypatch, "AXTextArea", "\tcd x\r\nls \n", app)
    assert result.ok and rules.NOTE_AS_CHARACTERS in result.text
    assert sent == [("ls", False), ("cd x\nls ", False)]
    alone = _typed(fakes, monkeypatch, "AXTextArea", "\n", app)
    assert not alone.ok and "nothing was sent" in alone.text
    assert len(sent) == 2


@pytest.mark.parametrize("surface", [SURFACE_DOCUMENT, SURFACE_NATIVE])
def test_on_macos_a_field_nobody_can_write_gets_no_break_at_an_end(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, surface: Any  # noqa: F811
) -> None:
    """A terminal panel inside an editor has the role and the window of a text field."""
    monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: surface)
    sent, rules, soft = _sent(monkeypatch), _rules(), surface == SURFACE_NATIVE
    result = _typed(fakes, monkeypatch, "AXTextArea", "ls\n", writable=False)
    assert result.ok and rules.WHY_MAY_BE_KEY in result.text
    inside = _typed(fakes, monkeypatch, "AXTextArea", "a\nb", writable=False)
    assert inside.ok and rules.NOTE_AS_CHARACTERS in inside.text
    assert sent == [("ls", soft), ("a\nb", soft)]


@pytest.mark.parametrize("surface", [SURFACE_WEB, None])
def test_on_macos_a_tab_at_an_end_is_no_key_on_a_web_page(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, surface: Any  # noqa: F811
) -> None:
    """Only a text with a line break goes in there as a value."""
    monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: surface)
    sent = _sent(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "a\tb\t")
    assert result.ok and _rules().WHY_MAY_BE_KEY in result.text
    assert sent == [("a\tb", False)]


def test_on_macos_a_text_for_no_named_field_goes_out_without_its_last_break(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _button(fakes, _PRESS_LADDER)
    monkeypatch.setattr(macos_driver.apps_macos, "is_frontmost", lambda _pid: True)
    sent = _sent(monkeypatch)
    result = macos_driver.MacOSBackend().type_text(_APP, None, "ls\n")
    assert result.ok and result.text.startswith("typed 2 character(s) into the focused element, ")
    assert sent == [("ls", False)]


def test_on_macos_no_break_goes_where_the_surface_is_not_known(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Option+Return runs a cell in some notebooks on a web page."""
    monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: None)
    result = _typed(fakes, monkeypatch, "AXTextArea", "a\nb")
    assert not result.ok and "nothing was sent" in result.text
    assert _posts(fakes) == []


class _Page:
    """A field of a web page as measured in Chrome: it drops typed breaks, and only a field with
    formatted text has children, once there is text in it."""

    def __init__(self, text: str = "", at: "tuple[int, int] | None" = (0, 0), rich: bool = False):
        self.text, self.at, self.rich = text, at, rich
        self.writes: list[str] = []
        self.focused = True
        self.takes = lambda text: text

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
        ffi = web.macos_ffi
        monkeypatch.setattr(macos_driver.set_value_macos, "surface_of", lambda *_a: SURFACE_WEB)
        monkeypatch.setattr(web, "_read", lambda _element: (self.text, self.at))
        monkeypatch.setattr(web, "_children", lambda _element: self.children())
        monkeypatch.setattr(ffi, "ax_set_str", self.write)
        monkeypatch.setattr(ffi, "ax_set_range", self.move)
        monkeypatch.setattr(ffi, "post_text", self.keys)
        monkeypatch.setattr(web.snapshot_macos, "holds_focus", lambda *_a: self.focused)
        clock = ManualClock()
        clock.install(monkeypatch, effect)
        clock.install(monkeypatch, web)

    def children(self) -> "int | None":
        return 1 if self.rich and self.text else 0

    def write(self, _element: object, _name: str, text: str) -> int:
        self.writes.append(text)
        self.text = self.takes(text)
        self.at = (len(self.text), 0)
        return 0

    def move(self, _element: object, _name: str, at: int, length: int) -> int:
        self.at = (at, length)
        return 0

    def keys(self, _pid: int, text: str, **_how: Any) -> None:
        assert self.at is not None
        start, end = self.at[0], sum(self.at)
        self.text = self.text[:start] + text.replace("\n", "") + self.text[end:]
        self.at = (start + len(text.replace("\n", "")), 0)


@pytest.mark.parametrize(
    ("before", "at", "text", "after", "caret"),
    [
        ("ab", (1, 0), "P\nQ", "aP\nQb", 4),
        ("ab", (0, 2), "P\nQ", "P\nQ", 3),
        ("ab", (2, 0), "\nc\n", "ab\nc\n", 5),
        ("", (0, 0), "x\ny\n", "x\ny\n", 4),
    ],
    ids=["at the caret", "over a selection", "at the end", "empty"],
)
def test_on_macos_a_web_page_gets_the_lines_as_one_write(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    before: str,
    at: Any,
    text: str,
    after: str,
    caret: int,  # noqa: F811
) -> None:
    page = _Page(before, at)
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", text)
    assert result.ok, result.text
    assert (page.text, page.at, len(page.writes)) == (after, (caret, 0), 1)
    assert f"typed {len(text)} character(s)" in result.text
    assert ("undo does not take it back" in result.text) is (before != "")
    assert ("The first line went in by keys" in result.text) is (before == "")


@pytest.mark.parametrize(
    ("before", "after", "said"),
    [("ab", "ab", "nothing was sent"), ("", "c", "only the line 'c' was typed")],
    ids=["with text", "empty"],
)
def test_on_macos_formatted_text_on_a_web_page_is_never_written_whole(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, before: str, after: str, said: str  # noqa: F811
) -> None:
    """That would lose the format. An empty field is told once a line is in it."""
    page = _Page(before, (len(before), 0), rich=True)
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "c\nd")
    assert not result.ok and said in result.text and "shift+return" in result.text
    assert (page.text, page.writes) == (after, [])


@pytest.mark.parametrize("why", ["no caret", "no text", "kind", "a break first"])
def test_on_macos_a_web_field_that_cannot_be_told_is_left_as_it_is(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, why: str  # noqa: F811
) -> None:
    page = _Page("" if why == "a break first" else "ab", None if why == "no caret" else (0, 0))
    if why == "no text":
        page.text = None  # type: ignore[assignment]
    if why == "kind":
        page.children = lambda: None  # type: ignore[method-assign]
    before = page.text
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "\nc" if why == "a break first" else "c\nd")
    assert not result.ok and "nothing was sent" in result.text
    assert (page.text, page.writes) == (before, [])


@pytest.mark.parametrize("before", ["ab", ""])
def test_on_macos_a_page_that_refuses_the_write_is_not_said_to_have_the_text(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, before: str  # noqa: F811
) -> None:
    page = _Page(before, (len(before), 0))
    page.write = lambda *_a: -25200  # type: ignore[method-assign]
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert not result.ok and "did not take the text" in result.text
    assert ("with the line 'x' typed" in result.text) is (before == "")


@pytest.mark.parametrize("why", ["stopped", "kind"])
def test_on_macos_the_line_that_went_in_is_named_whatever_ends_the_call(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, why: str  # noqa: F811
) -> None:
    """Else the whole text is typed again behind it."""
    page = _Page()
    asked: list[int] = []
    page.children = lambda: asked.append(1) or (None if why == "kind" else 0)  # type: ignore[method-assign, func-returns-value]
    page.install(monkeypatch)
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
    stopped = lambda: "Stopped." if asked and why == "stopped" else None  # noqa: E731
    with web.served_call.serving(web.served_call.ServedCall(refusal=stopped)):
        result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert not result.ok and "nly the line 'x'" in result.text and "formatted" not in result.text
    assert (page.text, page.writes) == ("x", [])


def test_on_macos_what_a_person_types_meanwhile_is_not_written_over(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    page = _Page("ab", (2, 0))

    def children() -> int:
        page.text, page.at = "abc", (3, 0)
        return 0

    page.children = children  # type: ignore[method-assign]
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert not result.ok and "changed while this call read it" in result.text
    assert (page.text, page.writes) == ("abc", [])


@pytest.mark.parametrize("slow", [True, False])
def test_on_macos_the_first_line_is_waited_for(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, slow: bool  # noqa: F811
) -> None:
    """The keys are taken a moment after they went out. Until then the field reads as empty."""
    page = _Page()
    page.install(monkeypatch)
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
    reads = [0]

    def read(_element: object) -> Any:
        reads[0] += 1
        return (
            ("", (0, 0))
            if page.text == "x" and (reads[0] < 4 or not slow)
            else (page.text, page.at)
        )

    monkeypatch.setattr(web, "_read", read)
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    if slow:
        assert result.ok and page.text == "x\ny"
    else:
        # Sent, and not known to be there: a page can cut a line at its own limit.
        assert not result.ok and "the keys of the line 'x' were sent" in result.text
        assert "was typed" not in result.text and page.writes == []


@pytest.mark.parametrize("how", ["stopped", "focus elsewhere"])
def test_on_macos_nothing_goes_in_after_a_stop_or_into_another_field(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, how: str  # noqa: F811
) -> None:
    page = _Page("ab" if how == "stopped" else "", (0, 0))
    page.focused = how == "stopped"
    page.install(monkeypatch)
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
    reads: list[int] = []
    monkeypatch.setattr(web, "_read", lambda _e: reads.append(1) or (page.text, page.at))
    stopped = lambda: "stopped" if how == "stopped" and len(reads) > 1 else None  # noqa: E731
    with web.served_call.serving(web.served_call.ServedCall(refusal=stopped)):
        result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert not result.ok and page.writes == []
    assert page.text == ("ab" if how == "stopped" else "")


@pytest.mark.parametrize("borrowed", [True, False])
def test_on_macos_a_click_while_the_field_is_read_gets_none_of_the_text(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, borrowed: bool  # noqa: F811
) -> None:
    """The keys go to the field that has the focus, so that is asked last."""
    page = _Page()
    page.install(monkeypatch)
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")

    def look(*_a: Any, **_k: Any) -> None:
        page.focused = False

    typed: list[str] = []
    monkeypatch.setattr(web.type_text_macos, "look", look)
    monkeypatch.setattr(
        web.type_text_macos,
        "type_into",
        lambda _app, text, *_a: typed.append(text) or (len(text), ""),
    )
    with pytest.raises(ComputerUseError, match="nothing was sent"):
        web.put(_APP, SimpleNamespace(index=3), object(), "x\ny", borrowed)
    assert (typed, page.text, page.writes) == ([], "", [])


@pytest.mark.parametrize("before", ["", "ab"])
def test_on_macos_a_page_gets_a_moment_to_take_the_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, before: str  # noqa: F811
) -> None:
    """Right after the focus is written the page still names another field, and an empty box was
    refused for it."""
    page = _Page(before, (0, 0))
    page.install(monkeypatch)
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
    asked: list[int] = []
    monkeypatch.setattr(
        web.snapshot_macos, "holds_focus", lambda *_a: asked.append(1) or len(asked) > 6
    )
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert result.ok, result.text
    assert page.text == "x\ny" + before


def test_on_macos_a_long_first_line_ends_where_a_borrowed_window_loses_the_focus(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The person clicks another field of that window while the line goes out in parts."""
    page = _Page()
    page.install(monkeypatch)
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
    typing = web.type_text_macos
    ManualClock().install(monkeypatch, typing)
    elsewhere: list[str] = []

    def keys(pid: int, text: str, **how: Any) -> None:
        if not page.focused:
            elsewhere.append(text)
            return
        page.__class__.keys(page, pid, text, **how)
        page.focused = False

    def hold(_app: Any, held: "list[object]", typed: str = "") -> bool:
        held.append(object())
        return not typed

    monkeypatch.setattr(web.macos_ffi, "post_text", keys)
    monkeypatch.setattr(web.macos_ffi, "release_all", lambda _held: None)
    monkeypatch.setattr(typing, "_hold_focused", hold)
    monkeypatch.setattr(typing, "check_keys", lambda _app: None)
    monkeypatch.setattr(typing.other_space_macos, "has_keys", lambda _app: True)
    monkeypatch.setattr(typing.apps_macos, "is_frontmost", lambda _pid: False)
    seen = typing.Look(
        lambda typed: typing._measure((page.text,), typed), typing._measure(("",), "x")
    )
    monkeypatch.setattr(typing, "look", lambda *_a, **_k: seen)
    rec = SimpleNamespace(index=3)
    with pytest.raises(ComputerUseError) as ended:
        web.put(_APP, rec, object(), "x" * 250 + "\ny", True)
    assert "only 200 character(s) were typed into element 3" in str(ended.value)
    assert "from character 201 on" in str(ended.value)
    assert (page.text, page.writes, elsewhere) == ("x" * 200, [], [])


@pytest.mark.parametrize("how", ["selected a word", "nothing"])
def test_on_macos_a_selection_a_person_makes_after_the_write_stays(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, how: str  # noqa: F811
) -> None:
    page = _Page("abc", (0, 0))
    page.install(monkeypatch)
    if how != "nothing":
        write = page.write

        def then_select(*args: Any) -> int:
            write(*args)
            page.at = (3, 2)
            return 0

        monkeypatch.setattr(macos_driver.macos_ffi, "ax_set_str", then_select)
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert result.ok and page.text == "x\nyabc"
    assert page.at == ((3, 0) if how == "nothing" else (3, 2))
    assert (_rules().NOTE_CARET in result.text) is (how != "nothing")


def test_on_macos_a_refused_write_is_no_success_when_the_text_was_there_already(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    page = _Page("x\ny", (0, 3))
    page.write = lambda *_a: -25200  # type: ignore[method-assign]
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert not result.ok and "did not take the text" in result.text


def test_on_macos_a_caret_that_does_not_move_is_said(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    page = _Page("ab", (1, 0))
    page.move = lambda *_a: -25205  # type: ignore[method-assign]
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
    assert result.ok and page.text == "ax\nyb"
    assert _rules().NOTE_CARET in result.text


def test_a_text_that_cannot_be_read_whole_is_no_text(fakes: _Fakes) -> None:  # noqa: F811
    """Written back, the part behind a NUL would be gone."""
    web = importlib.import_module("kiro_crew.computer_use.web_text_macos")
    handle = fakes.new_element()
    for text, want in (("a\U0001f600", "a\U0001f600"), ("a\0b", None), ("", "")):
        fakes.ax.attrs[(handle, "AXValue")] = fakes.new_string(text)
        assert web._read(handle)[0] == want
    assert web._read(handle)[1] == (0, 0)
    assert web._children(handle) is None
    fakes.ax.attrs[(handle, "AXSelectedTextRange")] = fakes.ax.ax_value(4, 5, 0)
    assert web._read(handle)[1] == (0, 0)
    fakes.ax.attrs[(handle, "AXValue")] = fakes.new_string("ab")
    assert web._read(handle)[1] is None


def test_on_macos_a_page_that_changes_the_text_is_said(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    page = _Page("ab", (2, 0))
    page.takes = lambda text: text[:3]
    page.install(monkeypatch)
    result = _typed(fakes, monkeypatch, "AXTextArea", "c\nd")
    assert not result.ok and "could not be read back with it" in result.text


def test_the_command_line_keeps_a_number_with_a_break_as_text() -> None:
    given = ["text=42\n", "value= 7", "element_index= 3", "screenshot= false"]
    want = {"text": "42\n", "value": " 7", "element_index": 3, "screenshot": False}
    assert cli._parse_kv_args(given) == want


def test_on_macos_a_break_alone_is_refused_there(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    shown: list[bool] = []
    monkeypatch.setattr(
        macos_driver.window_state_macos, "as_it_was", lambda *_a, **_k: shown.append(True)
    )
    result = _typed(fakes, monkeypatch, "AXTextField", "\n")
    assert not result.ok and "nothing was sent" in result.text
    assert _posts(fakes) == []
    assert shown == [], "no window comes out of the Dock for it"


@requires_symlinks
@pytest.mark.parametrize("one_line", [True, False])
def test_on_linux(tmp_path: Path, request: Any, one_line: bool) -> None:
    desk = make_desk(tmp_path, request)
    if one_line:
        desk.node(ENTRY).states.add(SINGLE_LINE)
    result = desk.backend.type_text(desk.app, desk.rec("Display"), "1\n2\n")
    assert result.ok, result.text
    assert desk.node(ENTRY).text == ("1 2" if one_line else "1\n2\n")
    assert (LEFT_OUT + SPACES in result.text) is one_line


@requires_symlinks
def test_a_value_that_is_set_is_the_value_that_was_given(tmp_path: Path, request: Any) -> None:
    """No key is sent for it, so nothing in it can send."""
    desk = make_desk(tmp_path, request)
    desk.node(ENTRY).states.add(SINGLE_LINE)
    assert desk.backend.set_value(desk.app, desk.rec("Display"), "1\n2\n").ok
    assert desk.node(ENTRY).text == "1\n2\n"


@requires_symlinks
def test_on_linux_a_field_that_takes_keys_alone_is_not_touched(
    tmp_path: Path, request: Any
) -> None:
    """The keys would need the focus there, so a text with a break in it is refused before that."""
    desk = make_desk(tmp_path, request)
    node = desk.node(ENTRY)
    node.interfaces.remove("org.a11y.atspi.EditableText")
    for text in ("1\n2", "\n"):
        result = desk.backend.type_text(desk.app, desk.rec("Display"), text)
        assert not result.ok and "computer_press_key" in result.text
    assert desk.display.fake_inputs == []


@requires_symlinks
def test_on_linux_a_field_that_takes_keys_alone_gets_the_text_without_its_last_break(
    tmp_path: Path, request: Any
) -> None:
    """As on main, where the servers trimmed it, and now the answer says so."""
    desk = make_desk(tmp_path, request)
    desk.node(ENTRY).interfaces.remove("org.a11y.atspi.EditableText")
    result = desk.backend.type_text(desk.app, desk.rec("Display"), "ab\n")
    assert result.ok and result.text.startswith("typed 2 character(s)"), result.text
    assert _rules().WHY_KEYS_ALONE in result.text
    assert len(desk.display.fake_inputs) == 4


@pytest.mark.parametrize("given", ["\t" + "x" * 300, "a\r\n" + "x" * 300])
def test_a_text_that_ends_early_says_how_it_was_counted(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, given: str  # noqa: F811
) -> None:
    """The place to go on from is not the same in the text that was given."""
    typing = macos_driver.type_text_macos
    note = typing.NOTE_REST_MOVED.format(next=201)
    monkeypatch.setattr(typing, "type_into", lambda *_a, **_k: (200, note))
    result = _typed(fakes, monkeypatch, "AXTextField", given)
    assert "from character 201 on" in result.text
    assert result.text.endswith(_rules().NOTE_COUNTED)


@requires_symlinks
def test_a_qt_field_that_took_a_part_says_how_it_counts(tmp_path: Path, request: Any) -> None:
    """An emoji is two there, and which of the characters it took is not known."""
    objects = calc_objects()
    objects[ENTRY].interfaces.append(ACTION)
    objects[ENTRY].actions = [("copy", "", "")]
    desk = make_desk(tmp_path, request, objects=objects, toolkit=("Qt", "6"))
    desk.node(ENTRY).insert_takes = lambda text: text[:1]
    result = desk.backend.type_text(desk.app, desk.rec("Display"), "\U0001f600ab")
    assert not result.ok and result.text.endswith(_rules().NOTE_UNITS)


@pytest.mark.parametrize("how", ["type_text", "set_value"])
def test_on_macos_a_field_that_is_gone_is_said_before_the_break(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, how: str  # noqa: F811
) -> None:
    """The tree is read again then, and what is there now may take more lines."""
    rec, _handle = _button(fakes, _PRESS_LADDER)
    gone = DriverResult(ok=False, text="the element is gone")
    monkeypatch.setattr(macos_driver, "_addressed", lambda *_a: contextlib.nullcontext(gone))
    result = getattr(macos_driver.MacOSBackend(), how)(_APP, replace(rec, role="AXTextField"), "\n")
    assert "the element is gone" in result.text and "one line" not in result.text


@requires_symlinks
def test_on_linux_a_text_that_went_in_partly_says_how_it_was_counted(
    tmp_path: Path, request: Any
) -> None:
    desk = make_desk(tmp_path, request)
    desk.node(ENTRY).states.add(SINGLE_LINE)
    desk.node(ENTRY).insert_takes = lambda text: text[:2]
    result = desk.backend.type_text(desk.app, desk.rec("Display"), "\n1234")
    assert not result.ok and "only 2 of 4" in result.text
    assert _rules().NOTE_COUNTED in result.text


@pytest.mark.parametrize("given", ["\tmilk", "milk\n", "a\r\nb"])
def test_a_typing_that_ends_early_says_what_was_not_going_to_be_typed(given: str) -> None:
    rules = _rules()
    kept, _note = rules.for_one_line(rules.typed(given), 1)
    assert rules.counted(given, kept) == rules.NOTE_COUNTED
    assert rules.counted("a\nb", "a\nb") == rules.counted("a\rb", "a\nb") == ""


def test_a_fast_run_leaves_a_quoted_text_with_a_break_to_the_agent() -> None:
    """Nobody would read there what the field did with it."""
    assert moves.text_in('type "milk\n"', "Notes") == ""
    assert moves.text_in('type "a\nb"', "Notes") == moves.text_in("type a\nb", "Notes") == ""
    assert moves.text_in('type " a b "', "Notes") == " a b "


def test_on_windows_no_break_at_an_end_goes_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """A field there does not say how many lines it takes, and one can take a break as Enter. Main
    sent none at an end either, since the servers trimmed it."""
    sent: list[str] = []
    ffi = windows_driver.windows_ffi
    monkeypatch.setattr(ffi, "send_text", lambda text: sent.append(text) or len(text))
    monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
    driver, rules = windows_driver.WindowsBackend(), _rules()
    result = driver.type_text(_APP, None, "\n one\r\ntwo \n")
    assert result.ok and sent == [" one\ntwo "]
    assert rules.WHY_LINES_UNKNOWN in result.text and rules.NOTE_AS_CHARACTERS in result.text
    assert driver.type_text(_APP, None, " one ").text.endswith("the focused element")
    alone = driver.type_text(_APP, None, "\n")
    assert not alone.ok and "nothing was sent" in alone.text
    assert sent == [" one\ntwo ", " one "]


@pytest.mark.parametrize(
    ("text", "goes"),
    [
        ("hello\n ", "hello "),
        (" \nhello", " hello"),
        (" \t\r\n a b\t \n ", "  a b  "),
        ("\n ", " "),
    ],
)
def test_on_windows_no_break_stays_behind_a_space(
    monkeypatch: pytest.MonkeyPatch, text: str, goes: str
) -> None:
    """The break of "hello", a break and a space went out, and a field can take it as Enter."""
    sent: list[str] = []
    ffi = windows_driver.windows_ffi
    monkeypatch.setattr(ffi, "send_text", lambda text: sent.append(text) or len(text))
    monkeypatch.setattr(ffi, "dpi_awareness_scope", contextlib.nullcontext)
    result = windows_driver.WindowsBackend().type_text(_APP, None, text)
    assert result.ok and sent == [goes]
    assert _rules().WHY_LINES_UNKNOWN in result.text
    assert _rules().NOTE_AS_CHARACTERS not in result.text


def test_where_the_kind_of_field_is_not_known_the_answer_says_what_went_out() -> None:
    """Windows: a field there does not tell how many lines it takes."""
    assert _rules().as_characters("milk") == ""
    assert "computer_press_key" in _rules().as_characters("milk\n")
