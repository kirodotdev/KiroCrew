"""What the log says of a drawing, with the logging that a gateway sets up by default.

``_setup_cli_logging`` writes a real ``gateway.log`` here, and its default keeps WARNING and
up. So a line that these tests find is one that a person finds, and no test raises the level.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from test_app_logs_reach_gateway_log import _logging_state  # noqa: F401 -- autouse
from test_desktop_agent_drawing import (  # noqa: F401 -- the fixtures are requested by name
    DESK,
    EDITOR,
    LINE,
    OTHER,
    RING,
    SCREEN,
    TEXT,
    editor,
    world,
)

from kiro_crew.cli import _setup_cli_logging, _stop_log_queue_listener
from kiro_crew.computer_use import drawing_screen_macos as ds
from kiro_crew.computer_use.desktop_agent import drawing
from kiro_crew.config import config_dir

SAYS = "desktop agent drawing: "


@pytest.fixture
def lines(world: Any) -> Any:  # noqa: F811
    """The lines of the drawing in the log so far. Asked for once, at the end of a test."""
    _setup_cli_logging("gateway", 0)

    def read() -> list[str]:
        _stop_log_queue_listener()
        said = (config_dir() / "gateway.log").read_text(encoding="utf-8")
        return [line.split(SAYS)[1] for line in said.splitlines() if SAYS in line]

    return read


@pytest.mark.asyncio
async def test_each_end_is_in_the_default_log_with_its_reason(world, lines) -> None:  # noqa: F811
    await world.draw(LINE, {**TEXT, "text": "my own words"})
    await world.drawings.clear(DESK)
    await world.draw(LINE, seconds=5)
    world.now += 5
    await world.look()
    await world.draw(LINE)
    world.drawings.end("the person pressed Stop")
    await world.settle()
    assert lines() == [
        "2 items end: its chat cleared it",
        "1 items end: its time is over",
        "1 items end: the person pressed Stop",
    ]


@pytest.mark.asyncio
async def test_hiding_is_one_line_for_each_change_and_not_for_each_look(
    world, lines  # noqa: F811
) -> None:
    await world.draw(LINE, TEXT)
    prompt = replace(SCREEN, prompt=True, asking=("SecurityAgent",))
    for screen in (SCREEN, replace(SCREEN, secure=True), prompt, ds.ScreenUnreadable("no"), SCREEN):
        world.screen = screen
        for _ in range(3):
            await world.look()
    assert lines() == [
        f"2 of 2 items hidden: {ds.WHY_SECURE}",
        f"2 of 2 items hidden: {ds.WHY_PROMPT} (SecurityAgent)",
        f"2 of 2 items hidden: {drawing.WHY_UNREADABLE}",
        "2 items in sight again",
    ]


@pytest.mark.asyncio
async def test_a_failed_read_is_not_said_to_be_a_busy_gateway(world, lines) -> None:  # noqa: F811
    """The process hides all on a scene with no reading, as it does on an old one."""
    await world.draw(LINE)
    world.screen, world.child.seen = ds.ScreenUnreadable("no"), False
    await world.look()
    world.screen = SCREEN
    await world.look()
    assert lines() == [
        f"1 of 1 items hidden: {drawing.WHY_UNREADABLE}",
        f"1 of 1 items hidden: {drawing.WHY_LATE}",
    ]


@pytest.mark.asyncio
async def test_a_mark_that_is_hidden_alone_says_why(world, editor, lines) -> None:  # noqa: F811
    await world.draw(RING, {**TEXT, "in": "display"}, app="Editor")
    helper = ds.WindowAt(13, 503, (690.0, 430.0, 100.0, 50.0), 101, "CompletionList")
    lost = replace(helper, bounds=ds.EVERYWHERE, layer=0, program="CursorHelper")
    small = replace(EDITOR, bounds=(*EDITOR.bounds[:2], 100.0, 100.0))
    for windows in (
        (helper, EDITOR),
        (lost, EDITOR),
        (OTHER,),
        (replace(EDITOR, bounds=ds.EVERYWHERE),),
        (small,),
        (EDITOR,),
    ):
        world.screen = replace(SCREEN, windows=windows)
        await world.look()
        await world.look()
    world.screen = replace(SCREEN, settings=(SCREEN.displays[0],))
    await world.look()
    assert lines() == [
        f"1 of 2 items hidden: {ds.WHY_COVERED} (CompletionList, layer 101)",
        f"1 of 2 items hidden: {ds.WHY_COVERED} (CursorHelper, layer 0, its place cannot be read)",
        f"1 of 2 items hidden: {drawing.WHY_AWAY}",
        f"1 of 2 items hidden: {drawing.WHY_LOST}",
        f"1 of 2 items hidden: {drawing.WHY_OUTSIDE}",
        "1 items in sight again",
        "1 of 2 items hidden: System Settings lies under its text",
    ]


@pytest.mark.asyncio
async def test_a_hidden_mark_that_ends_is_not_said_to_be_back(world, lines) -> None:  # noqa: F811
    first = await world.draw(TEXT)
    await world.draw(LINE)
    world.screen = replace(SCREEN, settings=(SCREEN.displays[0],))
    await world.look()
    await world.drawings.clear(DESK, frozenset(first["ids"]))
    await world.look()
    assert [line.split(":")[0] for line in lines()] == ["1 of 2 items hidden", "1 items end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["does not show it", "fails"])
async def test_a_fault_is_said_once(world, lines, monkeypatch, how) -> None:  # noqa: F811
    await world.draw(LINE)
    if how == "fails":
        monkeypatch.setattr(ds, "hides_all", lambda _screen: 1 / 0)
    slept: list[float] = []
    pause = asyncio.sleep

    async def sleep(seconds: float) -> None:
        if not seconds:
            return await pause(0)
        slept.append(seconds)
        if how != "fails":
            world.child.up, world.child.answers = False, [None, None]
        if len(slept) == 4:
            world.drawings.shown = ()

    monkeypatch.setattr(drawing.asyncio, "sleep", sleep)  # flake-ok: no look waits for a clock
    await world.drawings._run_watch()
    why = drawing.WHY_FAULT if how == "fails" else drawing.WHY_PROCESS
    assert lines() == [f"1 of 1 items hidden: {why}"]
