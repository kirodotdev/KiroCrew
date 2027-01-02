"""The target policy is asked about the title of the window that a reply shows.

A blocked-apps entry is matched against the window's title too, as the built-in rule for our own
dashboard in a browser is. A call asks the policy before it acts, and the act can change the
title: a click on another browser tab, or a start, whose window gets its own title a moment after
it came. What the call did is told then, and nothing of the window is.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable, _get_state

from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import structured
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.backend import running_refusal
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    SNAPSHOT_TTL_SECS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    AppRef,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_DRAW_APP,
    FAKE_FILES_APP,
    FakeComputerUseBackend,
)
from kiro_crew.testing.synthetic_credentials import github_classic

BLOCKED = "Family Vault"
WHY = "is a blocked target for computer use (added to the blocked list by the operator)"


@pytest.fixture(name="desk")
def desk_fixture(
    keystone: Path, fake_backend: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch
) -> FakeComputerUseBackend:
    _enable(keystone, extra_denied_apps=[BLOCKED.lower()])
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    return fake_backend


def _retitle(desk: FakeComputerUseBackend, app: AppRef, title: str) -> None:
    desk.stage_tree(app.key, replace(desk.trees[app.key], title=title))


def _save_button() -> int:
    """The number of the button "Save" in the window, which is read for it."""
    row = next(line for line in _get_state().splitlines() if '"Save"' in line)
    return int(row.split()[0])


def _press(
    desk: FakeComputerUseBackend, title: str, monkeypatch: pytest.MonkeyPatch
) -> "dict[str, Any]":
    """What to click in a window that has the title *title* after that."""
    save, click = _save_button(), desk.click

    def press(*args: Any, **kwargs: Any) -> Any:
        done = click(*args, **kwargs)
        _retitle(desk, FAKE_FILES_APP, title)
        return done

    monkeypatch.setattr(desk, "click", press)
    return {"app": FAKE_FILES_APP.name, "element_index": save}


def test_a_press_that_brings_up_a_blocked_window_shows_nothing_of_it(desk, monkeypatch) -> None:
    out = _dispatch(TOOL_CLICK, **_press(desk, BLOCKED, monkeypatch))
    assert "pressed element" in out and not out.startswith(ERROR_PREFIX), out
    assert WHY in out and "Search" not in out and BLOCKED not in out, out
    kept = cu_index.get_shared_index().get(FAKE_FILES_APP.window_key, session_key=_SESSION)
    assert kept is None


def test_a_press_that_brings_up_another_window_shows_it(desk, monkeypatch) -> None:
    out = _dispatch(TOOL_CLICK, **_press(desk, "Plans", monkeypatch))
    assert "pressed element" in out and "Plans" in out and WHY not in out, out


def test_a_quick_run_gets_nothing_of_a_blocked_window(desk, monkeypatch) -> None:
    args = _press(desk, BLOCKED, monkeypatch)
    result = structured.dispatch_structured(TOOL_CLICK, args, session_key=_SESSION)
    assert (result.ok, result.window) == (True, None), result


@pytest.mark.parametrize("title", [BLOCKED, "Plans"])
def test_rows_that_were_read_under_a_blocked_title_are_not_shown(
    desk, monkeypatch, title: str
) -> None:
    """A page can turn, be read, and turn back. So the title from before the rows counts too."""
    look = desk.snapshot

    def turned(*args: Any) -> Any:
        done = look(*args)
        return replace(done, snapshot=replace(done.snapshot, walked_title=title))

    monkeypatch.setattr(desk, "snapshot", turned)
    out = _get_state()
    assert (WHY in out, "Search" in out) == (title == BLOCKED, title != BLOCKED), out


@pytest.mark.parametrize("by_driver", [False, True], ids=["bytes", "file"])
@pytest.mark.parametrize(("title", "kept"), [(BLOCKED, 0), ("Plans", 1)])
def test_a_picture_of_a_blocked_window_is_neither_kept_nor_shown(
    desk, monkeypatch, tmp_path: Path, title: str, kept: int, by_driver: bool
) -> None:
    """The look can be the first to see the title. The picture of a window is a file, which the
    driver itself writes on Windows and on a Mac, and the one who watches gets it too, before the
    reply is made."""
    shown: "list[Any]" = []
    shots = tmp_path / "shots"
    shots.mkdir()
    look = desk.snapshot

    def writes_it(*args: Any) -> Any:
        done = look(*args)
        shot = shots / "shot-1.jpeg"
        shot.write_bytes(done.snapshot.image_jpeg)
        return replace(done, snapshot=replace(done.snapshot, image_path=str(shot)))

    if by_driver:
        monkeypatch.setattr(desk, "snapshot", writes_it)
    monkeypatch.setattr(cu_service, "_shot_dir", lambda: str(shots))
    monkeypatch.setattr(cu_service.floors, "emit_live_frame", shown.append)
    _retitle(desk, FAKE_FILES_APP, title)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, screenshot=True)
    assert (WHY in out, "Search" in out) == (not kept, bool(kept)), out
    assert (len(list(shots.iterdir())), len(shown)) == (kept, kept)


def test_a_look_at_a_blocked_window_keeps_none_of_its_controls(desk, monkeypatch) -> None:
    """When the window shows its first document again, a call goes by the last reading that was
    kept, and the refusal of a drift quotes the control that stands at its number there."""
    press, document = _press(desk, "Plans", monkeypatch), desk.trees[FAKE_FILES_APP.key]
    desk.restage_title(FAKE_FILES_APP.key, press["element_index"], "Hall safe")
    _retitle(desk, FAKE_FILES_APP, BLOCKED)
    assert WHY in _get_state()
    desk.stage_tree(FAKE_FILES_APP.key, document)
    out = _dispatch(TOOL_CLICK, **press)
    assert "pressed element" in out and "Hall safe" not in out, out


@pytest.mark.parametrize(
    ("tool", "aged"),
    [(TOOL_CLICK, False), (TOOL_LAUNCH_APP, False), (TOOL_CLICK, True)],
    ids=["drift", "second-start", "expired"],
)
def test_a_refused_call_shows_nothing_of_a_window_that_is_blocked_by_then(
    desk, tool: str, aged: bool
) -> None:
    """Each of these refusals shows the window as it is by then, and that of a drift quotes the
    control that stands at the number of the call."""
    save, index = _save_button(), cu_index.get_shared_index()
    if aged:
        read = index.held(FAKE_FILES_APP.window_key, session_key=_SESSION)
        old = replace(read, captured_at=read.captured_at - SNAPSHOT_TTL_SECS - 30)
        index.put(old, session_key=_SESSION)
    desk.restage_title(FAKE_FILES_APP.key, save, "Hall safe")
    _retitle(desk, FAKE_FILES_APP, BLOCKED)
    at = {"element_index": save} if tool == TOOL_CLICK else {}
    out = _dispatch(tool, app=FAKE_FILES_APP.name, **at)
    assert out.startswith(ERROR_PREFIX) and WHY in out, out
    assert not [text for text in ("Hall safe", "Search", BLOCKED) if text in out], out


def test_nothing_is_pressed_in_a_window_that_is_blocked_by_then(desk) -> None:
    """The control is the same, and the walk right before the press is the first to see the
    title."""
    save = _save_button()
    _retitle(desk, FAKE_FILES_APP, BLOCKED)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=save)
    assert out.startswith(ERROR_PREFIX) and WHY in out, out
    assert "click" not in [name for name, _call in desk.calls]


@pytest.mark.parametrize("tool", [TOOL_CLICK, TOOL_GET_STATE])
def test_a_title_that_came_later_is_refused_with_what_to_ask_of_the_person(
    desk, monkeypatch, tool: str
) -> None:
    """The refusal names the app, which nobody blocked. Without this the person is told that the
    app is on the list, and not that another tab of it will do."""
    args = {"app": FAKE_FILES_APP.name}
    if tool == TOOL_CLICK:
        args = _press(desk, BLOCKED, monkeypatch)
    else:
        _retitle(desk, FAKE_FILES_APP, BLOCKED)
    out = _dispatch(tool, **args)
    assert out.endswith(cu_service.TITLE_BY_NOW), out


def test_a_start_shows_nothing_of_a_window_that_gets_a_blocked_title(desk) -> None:
    _retitle(desk, FAKE_DRAW_APP, BLOCKED)  # the start itself sees "Untitled"
    out = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
    assert "launched Fake Draw; its window 'Untitled' is on screen" in out, out
    assert WHY in out and "Canvas" not in out and BLOCKED not in out, out


@pytest.mark.parametrize(("title", "told"), [("Plan.draw", "Plan.draw"), ("", "Untitled")])
def test_a_start_names_its_window_by_the_title_it_keeps(desk, title: str, told: str) -> None:
    _retitle(desk, FAKE_DRAW_APP, title)
    out = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
    assert f"launched Fake Draw; its window '{told}' is on screen" in out and "Canvas" in out, out


def test_a_title_is_one_line_of_what_a_start_tells(desk) -> None:
    """Else what a window calls itself would stand there like a row of it."""
    title, told = 'Hall\n  9 button "Kitchen"', "'Hall 9 button \"Kitchen\"'"
    _retitle(desk, FAKE_DRAW_APP, title)
    out = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
    assert f"launched Fake Draw; its window {told} is on screen" in out, out
    # So it is where the start itself has seen that title.
    seen = running_refusal(FAKE_DRAW_APP.name, replace(FAKE_DRAW_APP, window_title=title))
    assert told in seen.text and "\n" not in seen.text


@pytest.mark.parametrize("part", [False, True], ids=["whole", "part"])
def test_a_start_tells_no_credential_in_the_name_of_its_window(desk, part: bool) -> None:
    """The reply names the window twice, in its first line and over the rows. An editor can name
    its window by the first letters of its text, and only the rows show that they are part of a
    key."""
    key = github_classic()
    _retitle(desk, FAKE_DRAW_APP, key[:20] if part else f"token {key}")
    if part:
        desk.restage_title(FAKE_DRAW_APP.key, 1, key)
    out = _dispatch(TOOL_LAUNCH_APP, app=FAKE_DRAW_APP.name)
    told = re.search("its window '(.+)' is on screen", out)
    over = re.search('\nWindow: "(.+)", App: ', out)
    assert told and over and told[1] == over[1] and key[:20] not in told[1], out
