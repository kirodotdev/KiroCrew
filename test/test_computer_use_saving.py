"""What the reply of an action says when it asked an app to save: that the title of the window lost
its mark for unsaved changes, or that nothing shows it. A key that was sent is no file saved."""

from __future__ import annotations

from typing import Any, Callable

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable, _get_state

from kiro_crew import platform_compat
from kiro_crew.computer_use import saving
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import (
    TOOL_CLICK,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    DriverResult,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend, FakeNode


@pytest.mark.parametrize(
    "name, saves",
    [
        *((name, True) for name in ("Save", "save ", "Save…", "保存", "存储", "Speichern", "저장")),
        *((name, False) for name in ("Don't Save", "Don’t Save", "不保存", "不存储", "Save As…")),
        *((name, False) for name in ("Save and Send", "Save & Publish", "Replace", "Discard", "")),
        *((name, False) for name in ("另存为", "保存并发送", "Save for Later", "Saved")),
    ],
)
def test_only_the_whole_name_is_a_plain_save(name: str, saves: bool) -> None:
    assert saving.is_name(name) is saves


@pytest.mark.parametrize("mac", [True, False])
@pytest.mark.parametrize(
    "key, saves",
    [("cmd+s", True), ("ctrl+s", None), ("Ctrl+S", False), ("cmd+shift+s", False)]
    + [("s", False), ("alt+s", False), ("cmd+a", False), ("no+such", False)],
)
def test_which_key_saves(
    monkeypatch: pytest.MonkeyPatch, key: str, saves: "bool | None", mac: bool
) -> None:
    """Control-S is a key of its own on macOS, where the driver sends it as it is."""
    monkeypatch.setattr(platform_compat, "IS_MACOS", mac)
    assert saving.is_key(key) is ((not mac) if saves is None else saves)


@pytest.mark.parametrize(
    "before, after, saved",
    [
        ("*list.txt - Mousepad", "list.txt - Mousepad", True),
        ("● notes.md - Code", "notes.md - Code", True),
        ("list.txt * \u2014 Kate", "list.txt \u2014 Kate", True),
        ("notes.txt*", "notes.txt", True),
        ("notes.txt* - Editor", "notes.txt - Editor", True),
        ("*list.txt - Mousepad", "*list.txt - Mousepad", False),
        ("list.txt - Mousepad", "list.txt - Mousepad", False),  # it can be that nothing marks it
        ("*list.txt - Mousepad", "other.txt - Mousepad", False),  # another tab
        ("*Untitled 1 - Mousepad", "Save As", False),
        ("", "", False),
        ("2*3.txt", "2*3.txt", False),
    ],
)
def test_the_mark_that_went_is_what_shows_it(before: str, after: str, saved: bool) -> None:
    assert saving.told(before, after) == (saving.SAVED if saved else saving.NOT_SHOWN)


class _Editor:
    """The fake file app as an editor with one text and a menu."""

    def __init__(self, backend: FakeComputerUseBackend, title: str) -> None:
        self.backend, self.title, self.saves = backend, title, True
        self.show()
        act = backend.press_key, backend.click, backend.perform_action
        backend.press_key = self._acts(act[0])  # type: ignore[method-assign]
        backend.click = self._acts(act[1])  # type: ignore[method-assign]
        backend.perform_action = self._acts(act[2])  # type: ignore[method-assign]

    def _acts(self, act: Callable[..., DriverResult]) -> Callable[..., DriverResult]:
        def acts(*args: Any, **more: Any) -> DriverResult:
            result = act(*args, **more)
            if self.saves:
                self.title = self.title.replace("*", "")
            self.show()
            return result

        return acts

    def show(self) -> None:
        body = FakeNode(role="AXTextArea", title="Body", value="milk", focused=True)
        entry = FakeNode(role="AXMenuItem", title="Save", actions=("AXPress",))
        press = FakeNode(role="AXButton", title="Save", actions=("AXPress", "press"))
        bold = FakeNode(role="AXButton", title="Bold", actions=("AXPress",))
        rows = (body, entry, press, bold)
        self.backend.trees[FAKE_FILES_APP.key] = FakeNode(
            role="AXWindow", title=self.title, children=rows
        )


@pytest.fixture(name="editor")
def editor_fixture(keystone, fake_backend, monkeypatch) -> _Editor:  # noqa: F811
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    _enable(keystone)
    return _Editor(fake_backend, "*list.txt - Editor")


def _index(text: str, name: str) -> int:
    row = next(line for line in text.splitlines() if name in line)
    return int("".join(c for c in row.split()[0] if c.isdigit()))


@pytest.mark.parametrize("way", ["key", "menu", "button", "action"])
@pytest.mark.parametrize("saves", [True, False])
def test_the_reply_says_whether_the_window_shows_it(editor: _Editor, way: str, saves: bool) -> None:
    editor.saves = saves
    shown = _get_state()
    app = {"app": FAKE_FILES_APP.name}
    if way == "key":
        args = {**app, "element_index": _index(shown, "Body"), "key": "cmd+s"}
        text = _dispatch(TOOL_PRESS_KEY, **args)
    else:
        kind = "menuitem" if way == "menu" else "button"
        args = {**app, "element_index": _index(shown, f'{kind} "Save"')}
        # Linux and Windows call it a press.
        act = (TOOL_PERFORM_ACTION, {"action": "press"}) if way == "action" else (TOOL_CLICK, {})
        text = _dispatch(act[0], **args, **act[1])
    head = text.partition("\n\n")[0]
    assert (saving.SAVED in head) is saves and (saving.NOT_SHOWN in head) is not saves
    assert head.count("Effect:") == 1


def test_another_act_says_nothing_of_a_save(editor: _Editor) -> None:
    shown = _get_state()
    args = {"app": FAKE_FILES_APP.name, "element_index": _index(shown, "Bold")}
    text = _dispatch(TOOL_CLICK, **args)
    assert saving.SAVED not in text and saving.NOT_SHOWN not in text
