"""``computer_use.desktop_agent.drawing``: placing, the rule, and every end of a drawing.

The screen reader and the child are fakes; the rule (``drawing_screen_macos.why_not``), the
placing and the watch are real. Each end the module names has a test here, and so has each
thing that must keep it from being drawn at all.
"""

from __future__ import annotations

import asyncio
import math
import threading
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.computer_use import desktop_agent
from kiro_crew.computer_use import drawing_items as di
from kiro_crew.computer_use import drawing_screen_macos as ds
from kiro_crew.computer_use import macos_ffi, macos_keyboard_layout, point_guard_macos
from kiro_crew.computer_use.desktop_agent import drawing, hold
from kiro_crew.computer_use.types import (
    AppRef,
    ComputerUseError,
    DriverResult,
    ElementRec,
    Snapshot,
    StaleIndex,
)
from kiro_crew.testing.wait import async_wait_until, default_timeout

MAIN = (0.0, 0.0, 1440.0, 900.0)
SIDE = (1440.0, 0.0, 1000.0, 800.0)
EDITOR = ds.WindowAt(11, 501, (200.0, 100.0, 600.0, 400.0))
OTHER = ds.WindowAt(12, 502, (1500.0, 100.0, 400.0, 300.0))
SCREEN = ds.Screen(displays=(MAIN, SIDE), windows=(EDITOR, OTHER))
DESK = "dashboard:desk"

LINE = {"kind": "line", "points": [[0.1, 0.1], [0.4, 0.1]]}
TEXT = {"kind": "text", "text": "Look here", "points": [[0.1, 0.8]]}
WINDOW_LINE = {**LINE, "in": "window"}


async def _nothing() -> None:
    """What a child does before it answers: nothing."""


class _Child:
    """The drawing child: whether one runs, and the scenes it was given."""

    def __init__(self) -> None:
        self.scenes: list[dict] = []
        self.up = False
        self.answer: "int | None" = None
        self.kept: "int | None" = None
        self.measures = True
        #: Called as a new process starts, as a scene is being shown, and as one ends.
        self.starting: Any = lambda: None
        self.showing: Any = lambda: None
        self.stopping: Any = None
        #: How many items the one that runs shows.
        self.has = 0
        #: A scene is not answered until the child is ended.
        self.waits = False
        self.busy = False
        self.stuck = False
        #: The end that each scene and each keep carried.
        self.lates: list[float] = []
        self.killed = self.stops = 0
        #: Called just before a scene is sent, which asks then whether it is over.
        self.sending: Any = lambda: None
        #: Called while a text is measured.
        self.measuring: Any = lambda: None
        #: Awaited before an answer to ``keep``.
        self.keeping: Any = _nothing

    def kill(self) -> None:
        self.killed += 1

    @property
    def running(self) -> bool:
        return self.up

    async def start(self) -> None:
        if not self.up:
            self.up, self.has = True, 0
            self.starting()

    async def show(self, scene: dict, over: Any) -> int:
        self.sending()
        if not self.up or over():
            return 0
        while self.busy:  # one command at a time
            await asyncio.sleep(0)
        self.scenes.append(scene)
        self.lates.append(scene["late"])
        self.showing()
        while self.waits and self.up:
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.has = len(scene["items"]) if self.answer is None else self.answer
        return self.has if self.up else 0

    async def measure(self, texts: Any) -> Any:
        self.busy = True
        going = self.measuring()
        if going is not None:
            await going
        self.busy = False
        await asyncio.sleep(0)
        if not self.up or not self.measures:
            return None
        return {(t, size): [i * size * 0.6 for i in range(len(t) + 1)] for t, size in texts}

    async def keep(self, late: float) -> int:
        self.lates.append(late)
        while self.busy:  # one command at a time
            await asyncio.sleep(0)
        await self.keeping()
        if not self.up:
            return 0
        return self.has if self.kept is None else self.kept

    async def stop(self) -> None:
        self.stops += 1
        if self.stopping is not None:
            await self.stopping()
        self.up = False


class _World:
    """The fakes one test moves, and the drawings under test."""

    def __init__(self) -> None:
        self.screen: Any = SCREEN
        self.allowed = True
        self.held: "str | None" = None
        self.now = 100.0
        self.child = _Child()
        self.drawings = drawing.Drawings(
            child=self.child, read=self.read, clock=lambda: self.now  # type: ignore[arg-type]
        )

    def read(self) -> ds.Screen:
        if isinstance(self.screen, Exception):
            raise self.screen
        return self.screen if self.screen.at else replace(self.screen, at=self.now)

    async def look(self) -> None:
        """A look of the watch that begins in time, whatever a test did to the clock."""
        self.drawings._read_at = max(self.drawings._read_at, self.now)
        await self.drawings.look_again()

    async def draw(self, *items: Any, key: str = DESK, allowed: Any = None, **args: Any) -> dict:
        near, call = args.pop("near_pid", 0), args.pop("call", None)
        return await self.drawings.draw(
            drawing.read_request({"items": list(items), **args}),
            session_key=key,
            call=call or self.drawings.begin(),
            allowed=allowed or (lambda: self.allowed),
            refusal=lambda: self.held,
            near_pid=near,
        )

    async def settle(self) -> None:
        """Until the steps other threads asked for have run."""
        for _ in range(3):
            await asyncio.sleep(0)
        if self.drawings._ending is not None:
            await asyncio.wrap_future(self.drawings._ending)

    @property
    def last(self) -> list[str]:
        return [item["id"] for item in self.child.scenes[-1]["items"]]


@pytest.fixture
def world(monkeypatch) -> Any:
    monkeypatch.setattr(drawing, "redact_via_context", lambda text: text.replace("s3cret", "[R]"))
    # The watch runs when a test calls ``look_again``.
    monkeypatch.setattr(drawing.Drawings, "_start_watch", lambda self: None)
    made = _World()
    monkeypatch.setattr(drawing, "_shared", made.drawings)
    return made


# ── a call ──


@pytest.mark.asyncio
async def test_a_call_draws_its_items_signs_them_and_says_what_is_shown(world) -> None:
    answer = await world.draw(LINE, {**LINE, "color": "red"}, TEXT)
    assert answer == {
        "drawn": 3,
        "on_screen": 3,
        "seconds": 15,
        "display": 1,
        "displays": ["1440 x 900", "1000 x 800"],
    }
    # One ghost for the call's strokes; the text carries its own.
    assert world.last == ["g1.1", "1.1", "1.2", "1.3"]
    scene = world.child.scenes[-1]
    assert scene["displays"] == [list(MAIN), list(SIDE)]
    assert scene["seconds"] == 15.0


@pytest.mark.asyncio
async def test_a_wrong_item_is_named_and_the_others_are_drawn(world) -> None:
    long = {**TEXT, "text": "a\nb\nc\nd s3cret"}
    answer = await world.draw({"kind": "image"}, long, WINDOW_LINE)
    assert answer["drawn"] == 1 and answer["cut"] == [
        {"item": 2, "what": "the text was cut to 3 lines"}
    ]
    assert [r["item"] for r in answer["refused"]] == [1, 3]
    assert "name the app" in answer["refused"][1]["why"]
    nothing = await world.draw({"kind": "image"})
    assert nothing["drawn"] == 0 and nothing["on_screen"] == 1 and len(world.child.scenes) == 1


_POINTS = {"text": 1, "line": 2, "arrow": 2, "circle": 2, "box": 2, "path": 3}
WRONG: "dict[str, tuple[Any, ...]]" = {
    "kind": (None, 3, True, [], {}, "x"),
    "color": (None, 3, True, [], {}, "x"),
    "width": (None, 3, True, [], {}, "x"),
    "size": (None, 3, True, [], {}, "x"),
    "in": (None, 3, True, [], {}, "x"),
    "points": (None, 3, True, {}, "x"),
    "element": (None, 1.5, True, [], {}, "x", -1),
    "from": (None, 1.5, True, [], {}, "x", -1),
    "text": (None, 3, True, [], {}, ""),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", sorted(WRONG))
@pytest.mark.parametrize("kind", di.KINDS)
async def test_null_or_a_wrong_type_refuses_that_item_alone(world, editor, kind, field) -> None:
    good = {"kind": kind}
    if kind == "text":
        good["text"] = "hi"
    if kind == "ring" or field == "from" and kind == "arrow":
        good["element"] = 3
    else:
        good["points"] = [[0.1 * n, 0.2 * n] for n in range(1, _POINTS[kind] + 1)]
    assert (await world.draw(good, app="Editor"))["drawn"] == 1, good
    for value in WRONG[field]:
        bad = {**good, field: value}
        await world.drawings.clear(DESK)
        answer = await world.draw(bad, LINE, app="Editor")
        assert answer["drawn"] == 1 and answer["refused"][0]["item"] == 1, bad


@pytest.mark.asyncio
async def test_a_text_is_redacted_before_it_reaches_the_child(world) -> None:
    await world.draw({**TEXT, "text": "the s3cret"})
    assert world.child.scenes[-1]["items"][0]["lines"][0][0] == "the [R]"


@pytest.mark.asyncio
async def test_a_second_call_adds(world) -> None:
    await world.draw(LINE)
    assert (await world.draw(LINE))["on_screen"] == 2
    assert world.last == ["g1.1", "g2.1", "1.1", "2.1"]


@pytest.mark.asyncio
async def test_what_is_shown_at_once_is_bounded(world) -> None:
    await world.draw(*[LINE] * 24)
    answer = await world.draw(*[LINE] * 24)
    assert answer["drawn"] == 16 and answer["on_screen"] == di.MAX_SHOWN
    assert "at once" in answer["refused"][0]["why"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args, display", [({}, 0), ({"display": 2}, 1), ({"near_pid": 502}, 1), ({"near_pid": 9}, 0)]
)
async def test_the_display_is_the_named_one_or_the_apps(world, args, display) -> None:
    answer = await world.draw(LINE, **args)
    assert answer["display"] == display + 1
    assert world.child.scenes[-1]["items"][0]["display"] == display


BAD_REQUESTS = [
    {},
    {"items": []},
    {"items": [LINE] * 25},
    {"items": LINE},
    {"items": [LINE], "app": 3},
    {"items": [LINE], "app": "x" * 201},
    {"items": [LINE], "display": -1},
    {"items": [LINE], "display": True},
    {"items": [LINE], "seconds": 0},
    {"items": [LINE], "seconds": 301},
    {"items": [LINE], "seconds": 2.5},
    {"items": [LINE], "replace": True},
    {"items": [LINE], "color": "red"},
]


@pytest.mark.parametrize("body", BAD_REQUESTS)
def test_a_request_out_of_bounds_is_refused(body) -> None:
    with pytest.raises(drawing.DrawRefused):
        drawing.read_request(body)


@pytest.mark.asyncio
async def test_a_window_whose_place_is_not_known_is_drawn_on_by_nothing(world, editor) -> None:
    lost = replace(EDITOR, bounds=ds.EVERYWHERE)
    world.screen = replace(SCREEN, windows=(lost, replace(OTHER, pid=501)))
    with pytest.raises(drawing.DrawRefused, match="no window on the screen"):
        await world.draw(TEXT, app="Editor")
    # Nor does it say which display the person looks at: the app's other window does.
    assert (await world.draw(LINE, near_pid=501))["display"] == 2


@pytest.mark.asyncio
async def test_a_display_that_is_not_there_is_refused(world) -> None:
    with pytest.raises(drawing.DrawRefused, match="there are 2 displays"):
        await world.draw(LINE, display=3)


@pytest.mark.asyncio
async def test_nothing_is_drawn_when_it_may_not_be_or_the_screen_is_unreadable(world) -> None:
    world.held = "Paused by the person."
    with pytest.raises(drawing.DrawRefused, match="Paused by the person"):
        await world.draw(LINE)
    world.held, world.allowed = None, False
    with pytest.raises(drawing.DrawRefused, match="is off"):
        await world.draw(LINE)
    world.allowed, world.screen = True, ds.ScreenUnreadable("no")
    with pytest.raises(drawing.DrawRefused, match="could not be read"):
        await world.draw(LINE)
    assert world.child.scenes == [] and world.drawings.shown == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [0, 1])
async def test_a_child_that_does_not_show_it_all_shows_nothing(world, answer) -> None:
    world.child.answer = answer
    with pytest.raises(drawing.DrawRefused, match="could not be shown"):
        await world.draw(LINE, LINE)
    assert not world.child.up and world.drawings.shown == ()


# ── the rule ──


def _mark(rect=(300.0, 200.0, 50.0, 20.0), text=False) -> di.Mark:
    lines = (di.TextLine("x", rect),) if text else ()
    ends = (rect[:2], (rect[0] + rect[2], rect[1] + rect[3]))
    return di.Mark("text" if text else "line", (ends,), lines, "red", 2, 18, rect)


def test_nothing_is_drawn_on_a_locked_screen_beside_a_prompt_or_a_password() -> None:
    for text in (True, False):
        assert ds.why_not(_mark(text=text), None, replace(SCREEN, locked=True)) == ds.WHY_LOCKED
        assert ds.why_not(_mark(text=text), None, replace(SCREEN, prompt=True)) == ds.WHY_PROMPT
        assert ds.why_not(_mark(text=text), None, replace(SCREEN, secure=True)) == ds.WHY_SECURE
        assert ds.why_not(_mark(text=text), None, SCREEN) == ""


def test_text_is_never_over_system_settings_and_a_stroke_may_be() -> None:
    settings = replace(SCREEN, settings=((310.0, 0.0, 500.0, 500.0),))
    assert ds.why_not(_mark(text=True), None, settings) == ds.WHY_SETTINGS
    assert ds.why_not(_mark(), None, settings) == ""
    assert ds.why_not(_mark((100.0, 200.0, 50.0, 20.0), text=True), None, settings) == ""


def test_a_windows_mark_goes_when_the_window_moves_hides_or_is_covered() -> None:
    def why(*windows: ds.WindowAt) -> str:
        return ds.why_not(_mark(), EDITOR, replace(SCREEN, windows=windows))

    over = ds.WindowAt(13, 503, (320.0, 190.0, 300.0, 300.0))
    beside = ds.WindowAt(13, 503, (500.0, 190.0, 300.0, 300.0))
    assert why(EDITOR) == why(beside, EDITOR) == why(EDITOR, over) == ""
    # An inspector or a modal panel covers as any window does.
    assert why(over, EDITOR) == why(replace(over, layer=8), EDITOR) == ds.WHY_COVERED
    assert why(OTHER) == why() == why(over) == ds.WHY_WINDOW
    assert why(replace(EDITOR, bounds=(201.0, 100.0, 600.0, 400.0))) == ds.WHY_WINDOW
    assert why(replace(EDITOR, bounds=(200.0, 100.0, 600.0, 420.0))) == ds.WHY_WINDOW
    assert why(replace(EDITOR, pid=77)) == ds.WHY_WINDOW


# ── the ends ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        lambda w: setattr(w, "now", w.now + 15),
        lambda w: setattr(w, "allowed", False),
        lambda w: setattr(w, "screen", replace(SCREEN, locked=True)),
        lambda w: setattr(w, "screen", replace(SCREEN, prompt=True)),
        lambda w: setattr(w, "screen", replace(SCREEN, secure=True)),
        lambda w: setattr(w, "screen", replace(SCREEN, displays=(MAIN,))),
        lambda w: setattr(w, "screen", replace(SCREEN, ids=(3, 4))),
        lambda w: setattr(w, "screen", ds.ScreenUnreadable("no")),
        lambda w: setattr(w, "screen", RuntimeError("no")),
        lambda w: setattr(w.child, "up", False),
        lambda w: setattr(w.child, "kept", 0),
    ],
    ids=[
        "time",
        "off",
        "locked",
        "prompt",
        "secure entry",
        "displays",
        "another display",
        "unreadable",
        "fault",
        "child gone",
        "child empty",
    ],
)
async def test_the_watch_takes_everything_down(world, change) -> None:
    await world.draw(LINE, TEXT)
    await world.look()
    assert world.child.up and len(world.drawings.shown) == 2 and len(world.child.scenes) == 1
    change(world)
    await world.look()
    assert not world.child.up and world.drawings.shown == ()


@pytest.mark.asyncio
async def test_a_read_that_hangs_takes_everything_down(world, monkeypatch) -> None:
    await world.draw(LINE)
    release = threading.Event()
    monkeypatch.setattr(drawing, "LATE_SECS", 0.01)  # flake-ok: the read never ends
    monkeypatch.setattr(world.drawings, "_read", lambda: release.wait(default_timeout()))
    try:
        await world.look()
    finally:
        release.set()
    assert not world.child.up


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["pool", "turn", "answer", "measuring"])
async def test_a_look_that_waits_too_long_takes_everything_down(world, monkeypatch, by) -> None:
    """A password field has the focus, and what the watch needs does not come in time."""
    from kiro_crew.computer_use import dispatch_pool

    assert drawing.WATCH_SECS < drawing.LATE_SECS == 0.5
    await world.draw(LINE, TEXT)
    monkeypatch.setattr(drawing, "LATE_SECS", 0.05)  # flake-ok: what it waits for never comes
    release, never = threading.Event(), asyncio.Event()
    held: list[Any] = []
    if by == "pool":
        world.screen = replace(SCREEN, secure=True)
        pool = dispatch_pool.dispatch_executor()
        workers = dispatch_pool.MAX_DISPATCH_WORKERS
        held = [pool.submit(release.wait, default_timeout()) for _ in range(workers)]
    elif by == "turn":
        await world.drawings._turn.acquire()
    elif by == "answer":
        world.child.keeping = never.wait
    else:
        # A mark must go, and the child is busy with a text.
        world.child.busy, world.screen = True, replace(SCREEN, settings=(MAIN,))
    try:
        await asyncio.wait_for(world.look(), default_timeout())
        assert not world.child.up and world.drawings.shown == ()
    finally:
        release.set()
        for one in held:
            await asyncio.wrap_future(one)


@pytest.mark.asyncio
async def test_the_watch_drops_only_what_may_not_stay(world) -> None:
    await world.draw(LINE, TEXT, seconds=60)
    world.now += 5
    world.screen = replace(SCREEN, settings=(MAIN,))
    await world.look()
    assert world.last == ["g1.1", "1.1"] and world.child.up
    assert world.child.scenes[-1]["seconds"] == 55.0


@pytest.mark.parametrize(
    "windows, free",
    [
        # Left, right, above and below: the largest the text fits in.
        ([(501.0, 0.0, 499.0, 500.0)], "left"),
        ([(0.0, 0.0, 333.0, 500.0)], "right"),
        ([(0.0, 251.0, 1000.0, 249.0)], "above"),
        ([(0.0, 0.0, 1000.0, 201.0)], "below"),
        ([(300.0, 0.0, 100.0, 500.0)], "right"),
        # Two windows count as one, and one on another display as none.
        ([(0.0, 0.0, 300.0, 500.0), (400.0, 0.0, 200.0, 500.0)], "right"),
        ([(501.0, 0.0, 499.0, 500.0), (2000.0, 0.0, 10.0, 10.0)], "left"),
        # No side it fits in, or no window there.
        ([(100.0, 50.0, 800.0, 400.0)], ""),
        ([(2000.0, 0.0, 10.0, 10.0)], ""),
        ([], ""),
    ],
)
@pytest.mark.parametrize("at", [(0.0, 0.0), (-1000.0, 300.0)])
def test_a_text_fits_at_every_point_of_the_place_that_is_named(windows, free, at) -> None:
    import re

    display = (*at, 1000.0, 500.0)
    settings = tuple((x + at[0], y + at[1], w, h) for x, y, w, h in windows)
    screen = replace(SCREEN, displays=(MAIN, display), settings=settings)
    said = ds.free_of_settings((0.0, 0.0, 150.0, 60.0), display, screen)
    if not free:
        assert said == ""
        return
    assert said.startswith('; it fits with display 2, in "display" and its point at x ')
    x0, x1, y0, y1 = map(float, re.findall(r"\b\d(?:\.\d+)?\b", said.split("point at")[1]))
    first = settings[0]
    for px in (x0, x1):
        for py in (y0, y1):
            left, top = at[0] + px * 1000.0, at[1] + py * 500.0
            text = (left, top, 150.0, 60.0)
            # With room around it, clear of every window and inside the display.
            around = (left - 10.0, top - 10.0, 170.0, 80.0)
            assert not any(di.overlap(around, window) for window in settings)
            assert at[0] <= around[0] and around[0] + 170.0 <= at[0] + 1000.0
            assert at[1] <= around[1] and around[1] + 80.0 <= at[1] + 500.0
            side = {
                "left": text[0] + 150.0 <= first[0],
                "right": text[0] >= first[0] + first[2],
                "above": text[1] + 60.0 <= first[1],
                "below": text[1] >= first[1] + first[3],
            }
            assert side[free]


def test_a_side_the_text_is_too_wide_for_is_not_named() -> None:
    display = (0.0, 0.0, 1000.0, 500.0)
    screen = replace(SCREEN, displays=(display,), settings=((300.0, 0.0, 500.0, 400.0),))
    assert " x 0.02 to " in ds.free_of_settings((0.0, 0.0, 200.0, 60.0), display, screen)
    # Too wide for the left side, the largest: the strip below takes it.
    said = ds.free_of_settings((0.0, 0.0, 290.0, 60.0), display, screen)
    assert said.endswith("and y 0.83 to 0.85")
    assert ds.free_of_settings((0.0, 0.0, 290.0, 90.0), display, screen) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("on, number", [(MAIN, 1), (SIDE, 2)])
async def test_a_text_over_system_settings_is_told_where_it_fits_and_goes_there(
    world, editor, on, number
) -> None:
    import re

    x, y, width, height = on
    half = (x + width / 2, y, width / 2, height)
    # An app's window on that display, while the call's own display is the main one.
    editor_at = (x + 100.0, y + 100.0, width - 200.0, height - 200.0)
    window = replace(EDITOR, bounds=editor_at)
    editor.snap = replace(editor.snap, window_bounds=editor_at)
    editor.fresh = editor.snap
    world.screen = replace(SCREEN, windows=(window, OTHER), settings=(half,))
    answer = await world.draw({**TEXT, "in": "window", "points": [[0.7, 0.2]]}, app="Editor")
    assert answer["drawn"] == 0
    why = answer["refused"][0]["why"]
    assert "System Settings is open there, perhaps behind other windows" in why
    assert "on top" not in why
    named = re.search(r"display (\d), in .* x (\S+) to (\S+) and y (\S+) to (\S+)$", why)
    assert named and int(named[1]) == number
    x0, x1, y0, y1 = (float(named[n]) for n in range(2, 6))
    for point in ([x0, y0], [x1, y1]):
        again = {**TEXT, "in": "display", "points": [point]}
        assert (await world.draw(again, display=number))["drawn"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("second, ends", [(60, 63), (5, 8)])
async def test_a_call_that_draws_sets_one_end_for_all(world, second, ends) -> None:
    await world.draw(TEXT, seconds=20)
    world.now += 3
    await world.draw(LINE, seconds=second)
    assert world.child.scenes[-1]["seconds"] == second
    # One that draws nothing changes nothing.
    await world.draw({"kind": "image"}, seconds=300)
    world.now = 100 + ends - 0.5
    await world.look()
    assert len(world.drawings.shown) == 2 and world.child.up
    world.now += 0.5
    await world.look()
    assert world.drawings.shown == () and not world.child.up


@pytest.mark.asyncio
async def test_the_watch_runs_while_something_is_shown(monkeypatch) -> None:
    monkeypatch.setattr(drawing, "WATCH_SECS", 0)
    made = _World()
    await made.draw(LINE)
    assert made.drawings._allowed()
    watch = made.drawings._watch
    assert watch is not None and not watch.done()
    made.allowed = False
    await asyncio.wait_for(watch, default_timeout())
    assert not made.child.up
    # The closed chat is not kept by what it once drew.
    assert not made.drawings._allowed() and made.drawings._owner == ""


@pytest.mark.asyncio
async def test_the_watch_counts_from_read_to_read(world, monkeypatch) -> None:
    """The first look too: the child took 0.2 s to show the scene that this read allowed."""
    slept: list[float] = []
    took = iter([0.0, 0.1, 0.4])

    def slow() -> None:
        world.now += 0.2

    async def sleep(seconds: float) -> None:
        slept.append(round(seconds, 2))
        world.now += seconds

    async def look() -> None:
        # The read is at once, and the child's answer takes what it takes.
        world.drawings._read_at = world.now
        spent = next(took, None)
        world.now += spent or 0.0
        if spent is None:
            world.drawings._forget()

    world.child.showing = slow
    await world.draw(LINE)
    assert world.drawings._read_at == 100.0
    monkeypatch.setattr(world.drawings, "look_again", look)
    # The module's own name, so nothing else sleeps on it.
    monkeypatch.setattr(drawing, "asyncio", SimpleNamespace(sleep=sleep))
    await world.drawings._run_watch(world.drawings._scene)
    assert slept == [0.05, 0.25, 0.15, 0.0]


@pytest.mark.asyncio
async def test_every_command_carries_the_end_that_the_last_read_gives(world) -> None:
    """Only a read that allowed what is shown moves it, and not a call or a text it measures."""
    await world.draw(LINE)
    assert world.child.lates == [100.5]
    world.now += 0.3
    await world.drawings.look_again()
    assert world.child.lates[1:] == [pytest.approx(100.8)]
    world.now += 0.1
    # The call first asks what is still there, with the end that was, and then reads.
    await world.draw(TEXT)
    assert world.child.lates[2:] == [pytest.approx(100.8), pytest.approx(100.9)]


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["clear", "act"])
async def test_what_ends_a_scene_as_it_is_sent_keeps_it_from_the_child(world, by) -> None:
    """After the gate, and before the write: the first scene of a chat, with no owner yet."""
    going: list[Any] = []

    def land() -> None:
        if by == "act":
            world.drawings._ends += 1
        else:
            for call in world.drawings._begun:
                call.cleared.add(DESK)

    world.child.sending = land
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)
    assert world.child.scenes == [] and not world.child.up and not going


@pytest.mark.asyncio
async def test_the_watch_of_a_scene_that_ended_leaves_the_next_one(world, monkeypatch) -> None:
    """It waits for the turn that the next call has, and its time runs out there."""
    await world.draw(LINE)
    old = world.drawings._scene
    turn = world.drawings._turn
    await turn.acquire()
    monkeypatch.setattr(world.drawings, "_left", lambda: 0.01)  # flake-ok: the turn never comes
    look = asyncio.ensure_future(world.drawings.look_again())
    await asyncio.sleep(0)
    # The first scene is over, and another one is shown.
    world.drawings._scene, stops = object(), world.child.stops
    await look
    assert world.child.stops == stops and world.child.up and world.drawings.shown
    turn.release()
    # The old watch has nothing left to do, and the new one is its own.
    await asyncio.wait_for(world.drawings._run_watch(old), default_timeout())
    assert world.child.up


@pytest.mark.asyncio
async def test_the_old_watch_has_no_say_while_the_next_scene_is_shown(world, monkeypatch) -> None:
    """The time of the first scene runs out as the child shows the second one."""
    await world.draw(LINE)

    def late() -> None:
        monkeypatch.setattr(world.drawings, "_left", lambda: 0.0)
        going.append(asyncio.ensure_future(world.drawings._run_watch(old)))

    going: list[Any] = []
    old, world.child.showing = world.drawings._scene, late
    assert (await world.draw(TEXT))["on_screen"] == 2
    await asyncio.gather(*going)
    assert world.child.up and len(world.drawings.shown) == 2


@pytest.mark.asyncio
async def test_a_look_that_changes_nothing_starts_the_time_anew(world) -> None:
    await world.draw(LINE)
    world.now += 0.3
    await world.drawings.look_again()
    assert world.drawings._read_at == pytest.approx(100.3) and world.child.up
    # The next one is over the time that the last read gave.
    world.now += 0.6
    await world.drawings.look_again()
    assert not world.child.up


@pytest.mark.asyncio
@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize("late", ["the answer", "the send"])
async def test_a_scene_that_is_not_shown_in_time_is_taken_down(
    world, monkeypatch, later, late
) -> None:
    """The time runs from the read that allowed the scene, not from the child's answer."""
    if later:
        await world.draw(TEXT)
    if late == "the answer":
        monkeypatch.setattr(drawing, "LATE_SECS", 0.05)  # flake-ok: the answer never comes
        world.child.waits = True
    else:
        # What came between the read and the send took all the time there is.
        look = world.drawings._look
        world.drawings._look = lambda allowed: (look(allowed), setattr(world, "now", 100.6))[0]
    with pytest.raises(drawing.DrawRefused, match="could not be shown"):
        await asyncio.wait_for(world.draw(LINE), default_timeout())
    assert not world.child.up and world.drawings.shown == ()


@pytest.mark.asyncio
async def test_clear_says_how_many_there_were(world) -> None:
    assert await world.drawings.clear(DESK) == 0
    await world.draw(LINE, TEXT)
    assert await world.drawings.clear(DESK) == 2
    assert not world.child.up and world.drawings.shown == ()


def _run(state: str, key: str = DESK) -> hold.RunState:
    return hold.RunState(state=state, session_key=key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "end",
    [
        lambda d: d.run_changed(_run(hold.RUN_STOPPED)),
        lambda d: d.run_changed(_run(hold.RUN_PAUSED)),
        lambda d: d.run_changed(_run(hold.RUN_RUNNING, "dashboard:other")),
        lambda d: d.turn_failed(DESK),
        lambda d: d.end("Computer Use off"),
    ],
    ids=["stop", "pause", "another chat", "turn failed", "off"],
)
async def test_an_end_from_any_thread_takes_everything_down(world, end) -> None:
    await world.draw(LINE, TEXT)
    thread = threading.Thread(target=end, args=(world.drawings,))
    thread.start()
    thread.join()
    await world.settle()
    assert not world.child.up and world.drawings.shown == ()


@pytest.mark.asyncio
async def test_a_turn_that_ends_as_it_should_leaves_the_drawing(world) -> None:
    await world.draw(LINE)
    world.drawings.run_changed(_run(hold.RUN_RUNNING))
    world.drawings.run_changed(_run(hold.RUN_IDLE))
    world.drawings.turn_failed("dashboard:other")
    await world.settle()
    assert world.child.up and len(world.drawings.shown) == 1


STOPS = {
    "stop": lambda d: d.end("stop"),
    "pause": lambda d: d.run_changed(_run(hold.RUN_PAUSED)),
    "run over": lambda d: d.run_changed(_run(hold.RUN_IDLE)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", sorted(STOPS))
@pytest.mark.parametrize("when", ["read", "start", "measure", "show"])
async def test_an_end_that_lands_while_it_is_made_leaves_nothing(world, when, stop) -> None:
    def land() -> None:
        STOPS[stop](world.drawings)

    if when == "read":
        world.drawings._read = lambda: (land(), SCREEN)[1]  # type: ignore[func-returns-value]
    elif when == "start":
        world.child.starting = land
    elif when == "measure":
        world.child.measuring = land
    else:
        world.child.showing = land
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)
    await world.settle()
    assert not world.child.up and world.drawings.shown == ()
    assert len(world.child.scenes) == (1 if when == "show" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["act", "clear", "stop", "newer run"])
async def test_what_came_before_the_call_was_read_still_ends_it(world, monkeypatch, how) -> None:
    """The route reads the counter first; its caller check and its body come after that."""
    call = world.drawings.begin()
    if how == "act":
        await asyncio.to_thread(desktop_agent.acting)
    elif how == "clear":
        await world.drawings.clear(DESK)
    elif how == "stop":
        world.drawings.end("stop")
    else:
        call.run -= 1
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE, call=call)
    assert world.child.scenes == [] and not world.child.up
    # The next call is a new one.
    assert (await world.draw(LINE))["drawn"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["starting", "measuring"])
async def test_a_switch_turned_off_while_it_is_prepared_is_seen(world, when) -> None:
    setattr(world.child, when, lambda: setattr(world, "allowed", False))
    with pytest.raises(drawing.DrawRefused, match="is off"):
        await world.draw(LINE)
    assert world.child.scenes == [] and not world.child.up


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "all", "some"])
async def test_the_watch_goes_on_while_a_text_is_measured(world, editor, change) -> None:
    await world.draw(RING, {**TEXT, "in": "display"}, app="Editor")
    if change == "all":
        world.screen = replace(SCREEN, prompt=True)
    elif change != "none":
        # The person scrolled: the ring goes, and the note stays.
        world.screen = replace(SCREEN, touched_at=100.5, at=101.0)
    looks: list[Any] = []

    async def look() -> None:
        looks.append(asyncio.ensure_future(world.look()))
        if change == "all":
            await looks[0]  # done before the measuring is

    world.child.measuring = look
    if change in ("none", "some"):
        assert (await world.draw(TEXT))["on_screen"] == (3 if change == "none" else 2)
    else:
        with pytest.raises(drawing.DrawRefused, match="could not be shown"):
            await world.draw(TEXT)
        assert not world.child.up
    await looks[0]


@pytest.mark.asyncio
async def test_nothing_is_read_for_a_chat_that_may_not_draw(world, editor) -> None:
    world.allowed = False
    editor.resolve_app = lambda name: 1 / 0  # type: ignore[method-assign, assignment, return-value]
    world.drawings._read = lambda: 1 / 0  # type: ignore[assignment, return-value]
    with pytest.raises(drawing.DrawRefused, match="is off"):
        await world.draw(RING, app="Editor")
    assert not editor.walks and not world.child.up


@pytest.mark.asyncio
async def test_the_elements_are_read_after_the_texts_are_measured(world, editor) -> None:
    world.child.measuring = lambda: editor.walks.append("measured")
    await world.draw(RING, {**TEXT, "in": "display"}, app="Editor")
    assert editor.walks[0] == "measured" and len(editor.walks) == 2


@pytest.mark.asyncio
async def test_a_clear_says_that_a_killed_child_has_not_ended(world) -> None:
    await world.draw(LINE)
    world.child.stuck = True
    # And so does the next one, though nothing is noted as shown, and that of another chat.
    for key in (DESK, DESK, "dashboard:other"):
        with pytest.raises(drawing.DrawRefused, match="may still be shown"):
            await world.drawings.clear(key)
    # Each asked once more for its end; it has ended when that is over.
    tried = world.child.stops

    async def end() -> None:
        world.child.stuck = False

    world.child.stopping = end
    assert await world.drawings.clear("dashboard:other") == 0 and world.child.stops == tried + 1


@pytest.mark.asyncio
async def test_the_failed_turn_of_another_chat_does_nothing(world) -> None:
    before = world.drawings._ends
    world.drawings.turn_failed("dashboard:plain")
    await world.draw(LINE)
    world.drawings.turn_failed("dashboard:plain")
    await world.settle()
    assert world.drawings._ends == before and world.child.up


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["measuring", "showing"])
async def test_the_clear_of_another_chat_changes_nothing(world, when) -> None:
    """The first drawing of a chat is under way, and has no owner on the screen yet."""
    going: list[Any] = []

    def land() -> None:
        going.append(asyncio.ensure_future(world.drawings.clear("dashboard:old")))

    setattr(world.child, when, land)
    assert (await world.draw(LINE))["on_screen"] == 1
    assert await going[0] == 0 and world.child.up
    # A call that is over is not kept.
    del going[:]
    import gc

    gc.collect()
    assert not world.drawings._begun


@pytest.mark.asyncio
async def test_no_read_starts_once_the_gateway_stops(world, monkeypatch) -> None:
    from kiro_crew.computer_use import dispatch_pool

    await world.draw(LINE)
    monkeypatch.setattr(dispatch_pool, "shutdown_event", SimpleNamespace(is_set=lambda: True))
    await world.look()
    assert not world.child.up
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)


@pytest.mark.asyncio
async def test_a_pause_takes_the_old_and_the_new_down(world) -> None:
    await world.draw(LINE)
    world.child.showing = lambda: world.drawings.run_changed(_run(hold.RUN_PAUSED))
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(TEXT)
    await world.settle()
    assert not world.child.up and world.drawings.shown == ()


@pytest.mark.asyncio
async def test_another_chat_ends_no_drawing_in_the_making(world) -> None:
    async def land() -> None:
        world.drawings.turn_failed("dashboard:plain")

    going: list[Any] = []
    world.child.showing = lambda: going.append(asyncio.ensure_future(land()))
    assert (await world.draw(LINE))["on_screen"] == 1
    await asyncio.gather(*going)


@pytest.mark.asyncio
async def test_a_prompt_that_opens_while_the_child_starts_is_seen(world) -> None:
    def start() -> None:
        world.screen = replace(SCREEN, prompt=True)

    world.child.starting = start
    answer = await world.draw(LINE)
    assert answer["drawn"] == 0 and world.child.scenes == []
    # Nothing is shown, so the child it started is ended.
    assert not world.child.up


@pytest.mark.asyncio
async def test_a_new_item_is_judged_with_the_ones_already_there(world) -> None:
    await world.draw(TEXT)
    world.screen = replace(SCREEN, settings=(MAIN,))
    answer = await world.draw(LINE)
    # The text lies over System Settings now: the same reading takes it away.
    assert (answer["drawn"], answer["on_screen"]) == (1, 1)
    assert world.last == ["g2.1", "2.1"]


@pytest.mark.asyncio
async def test_a_first_read_that_hangs_is_refused_in_time(world, monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(drawing, "READ_SECS", 0.01)  # flake-ok: the read never ends
    monkeypatch.setattr(world.drawings, "_read", lambda: release.wait(default_timeout()))
    try:
        with pytest.raises(drawing.DrawRefused, match="could not be read"):
            await world.draw(LINE)
    finally:
        release.set()
    assert world.child.scenes == [] and not world.child.up


@pytest.mark.asyncio
async def test_another_chat_clears_nothing_and_adds_to_nothing(world) -> None:
    await world.draw(LINE)
    assert await world.drawings.clear("dashboard:old") == 0 and world.child.up
    await world.draw(TEXT, key="dashboard:new")
    assert world.last == ["2.1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["closed", "called off", "not measured"])
async def test_a_refusal_of_one_chat_leaves_the_drawing_of_another(world, why) -> None:
    """Chat A's call came first, and chat B has drawn since; then A may not draw."""
    call = world.drawings.begin()
    await world.draw(LINE)
    if why == "called off":
        await world.drawings.clear("dashboard:a")
    world.child.measures = why != "not measured"
    with pytest.raises(drawing.DrawRefused):
        await world.draw(TEXT, key="dashboard:a", call=call, allowed=lambda: why != "closed")
    assert world.child.up and [s.id for s in world.drawings.shown] == ["1.1"]
    assert len(world.child.scenes) == 1


@pytest.mark.asyncio
async def test_clear_waits_until_a_drawing_on_its_way_is_gone(world) -> None:
    """The first scene of the chat has reached the child, and its answer has not come back."""
    world.child.waits, going = True, []

    async def clear() -> int:
        count = await world.drawings.clear(DESK)
        assert not world.child.up and world.drawings.shown == ()
        return count

    def show() -> None:
        going.append(asyncio.ensure_future(clear()))
        # The child answers now, so the scene is on the screen when the clear waits.
        world.child.waits = False

    world.child.showing = show
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)
    assert await going[0] == 0


@pytest.mark.asyncio
async def test_the_most_that_may_be_shown_fits_one_command(world) -> None:
    import json

    from kiro_crew.computer_use import annotation_proc

    path = {
        "kind": "path",
        "points": [[0.1 + (i * 0.37) % 0.8, 0.1 + (i * 0.61) % 0.8] for i in range(56)],
    }
    far = (-10000.0, -10000.0, 9999.9, 9999.9)
    world.screen = replace(SCREEN, displays=(far,))
    for _ in range(2):
        await world.draw(*[path] * 20, seconds=300)
    assert len(world.drawings.shown) == di.MAX_SHOWN
    assert len(json.dumps(world.child.scenes[-1])) < annotation_proc.MAX_LINE_BYTES


@pytest.mark.asyncio
async def test_the_gateways_end_takes_it_down(world) -> None:
    await world.draw(LINE)
    await world.drawings.shutdown()
    assert not world.child.up


@pytest.mark.asyncio
async def test_a_failed_read_in_a_second_call_takes_the_first_down(world) -> None:
    await world.draw(LINE)
    world.screen = ds.ScreenUnreadable("no")
    with pytest.raises(drawing.DrawRefused, match="could not be read"):
        await world.draw(TEXT)
    assert not world.child.up and world.drawings.shown == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["cleared", "restarted"])
async def test_what_the_child_took_down_is_never_sent_again(world, lost) -> None:
    """The gateway stalled and the child cleared itself, or another one runs now."""
    await world.draw(LINE, TEXT)
    if lost == "cleared":
        world.child.has = 0
    else:
        world.child.up = False
    answer = await world.draw(LINE)
    assert answer["on_screen"] == 1 and world.last == ["g2.1", "2.1"]


@pytest.mark.asyncio
async def test_two_draws_at_once_are_drawn_one_after_the_other(world) -> None:
    answers = await asyncio.gather(world.draw(LINE), world.draw(TEXT))
    # Each call reads on a worker thread before it waits its turn, so either may go first.
    assert sorted(a["on_screen"] for a in answers) == [1, 2] and len(world.drawings.shown) == 2


# ── an app's window and its elements ──


class _Service:
    def __init__(self) -> None:
        self.app = AppRef(name="Editor", pid=501, window_id=11)
        self.snap = Snapshot(
            app=self.app,
            window_bounds=EDITOR.bounds,
            elements=(
                ElementRec(0, "AXWindow"),
                ElementRec(3, "AXButton", title="Save", depth=1, frame=(500.0, 340.0, 80.0, 24.0)),
                ElementRec(4, "AXRow", title="Low", depth=1, frame=(0.0, 900.0, 80.0, 24.0)),
                ElementRec(5, "AXRow", title="None", depth=1),
            ),
        )
        self.stale: "Exception | None" = None
        #: What the window's tree is when it is walked again; the model's own by default.
        self.now: "tuple[ElementRec, ...] | None" = None
        self.fresh: "Snapshot | None" = None
        self.walks: list[Any] = []
        self.backend = self
        self.index = self
        self.last: "str | None" = None

    def last_read(self, app: AppRef, *, session_key: str) -> "str | None":
        return self.last

    def snapshot(self, app: AppRef, req: Any) -> DriverResult:
        self.walks.append(req)
        fresh = self.fresh or self.snap
        fresh = fresh if self.now is None else replace(fresh, elements=self.now)
        return DriverResult(ok=True, snapshot=fresh)

    def resolve_app(self, name: str) -> AppRef:
        if name != "Editor":
            raise ComputerUseError(f"no app {name}")
        return self.app

    def anchor_verifier(self) -> None:
        return None

    def cached(self, app: AppRef, *, session_key: str) -> Snapshot:
        assert session_key == DESK
        if self.stale is not None:
            raise self.stale
        return self.snap

    def element(self, snap: Snapshot, index: int) -> ElementRec:
        for rec in snap.elements:
            if rec.index == index:
                return rec
        raise StaleIndex(f"no element {index}")


@pytest.fixture
def editor(monkeypatch) -> _Service:
    from kiro_crew.computer_use import enable_state, policy, service

    fake = _Service()
    monkeypatch.setattr(service, "get_shared_service", lambda: fake)
    monkeypatch.setattr(enable_state, "load_state", lambda: {})
    monkeypatch.setattr(enable_state, "load_policy_config", lambda _state: None)
    monkeypatch.setattr(policy, "check_app", lambda *a, **k: None)
    return fake


RING = {"kind": "ring", "element": 3}


@pytest.mark.asyncio
async def test_an_app_places_its_items_on_its_window(world, editor) -> None:
    answer = await world.draw(LINE, RING, {**TEXT, "in": "display"}, app="Editor")
    assert answer["drawn"] == 3
    line, ring, text = world.drawings.shown
    assert line.window == ring.window == EDITOR and text.window is None
    assert line.mark.strokes[0][0] == pytest.approx((260.0, 140.0))
    assert di.overlap(ring.mark.rect, (700.0, 440.0, 80.0, 24.0))


@pytest.mark.asyncio
async def test_an_item_is_on_the_display_where_it_lies_not_its_windows(world, editor) -> None:
    wide = ds.WindowAt(11, 501, (900.0, 100.0, 1000.0, 400.0))  # its middle is on the main one
    world.screen = replace(SCREEN, windows=(wide,))
    editor.snap = replace(
        editor.snap,
        window_bounds=wide.bounds,
        elements=(
            ElementRec(0, "AXWindow"),
            ElementRec(3, "AXButton", title="Save", depth=1, frame=(700.0, 300.0, 80.0, 24.0)),
        ),
    )
    right = {"kind": "line", "points": [[0.7, 0.5], [0.9, 0.5]]}
    left = {"kind": "line", "points": [[0.1, 0.5], [0.3, 0.5]]}
    answer = await world.draw(RING, right, left, app="Editor")
    assert answer["display"] == 1
    assert answer["on_another_display"] == [{"item": 1, "display": 2}, {"item": 2, "display": 2}]
    assert [s.display for s in world.drawings.shown] == [SIDE, SIDE, MAIN]
    # Its middle is on one of them, and its width reaches the other.
    edge = {"kind": "line", "points": [[0.538, 0.2], [0.538, 0.8]], "width": "thick"}
    assert "past the edge" in (await world.draw(edge, app="Editor"))["refused"][0]["why"]
    across = await world.draw({"kind": "line", "points": [[0.1, 0.5], [0.9, 0.5]]}, app="Editor")
    assert "past the edge" in across["refused"][0]["why"]


@pytest.mark.asyncio
async def test_all_of_it_goes_before_the_run_acts(world, editor) -> None:
    await world.draw(RING, {**TEXT, "in": "display"}, app="Editor")
    await asyncio.to_thread(desktop_agent.acting)
    # Gone when it returns.
    assert not world.child.up and world.drawings.shown == ()
    # One that is on its way to the child goes too.
    going: list[Any] = []
    world.child.showing = lambda: going.append(
        asyncio.ensure_future(asyncio.to_thread(desktop_agent.acting))
    )
    world.child.waits = True
    with pytest.raises(drawing.DrawRefused, match="an action began"):
        await world.draw(TEXT)
    await asyncio.gather(*going)
    assert world.drawings.shown == () and not world.child.up


@pytest.mark.asyncio
async def test_an_act_never_waits_for_a_read(world) -> None:
    await world.draw(TEXT)
    reading, go_on = threading.Event(), threading.Event()

    def slow() -> ds.Screen:
        reading.set()
        go_on.wait(default_timeout())
        return SCREEN

    world.drawings._read = slow
    # The look itself, without the time it has: only the order counts here.
    look = asyncio.ensure_future(world.drawings._look_once(world.drawings._scene))
    await async_wait_until(reading.is_set)
    await asyncio.to_thread(desktop_agent.acting)
    # The look still holds the turn, and the text is off the screen.
    assert not look.done() and not world.child.up
    go_on.set()
    await look
    assert world.drawings.shown == () and len(world.child.scenes) == 1


@pytest.mark.asyncio
async def test_an_act_waits_a_moment_at_most_and_not_at_all_with_no_child(
    world, monkeypatch
) -> None:
    desktop_agent.acting()  # nothing was ever drawn
    with monkeypatch.context() as patch:
        patch.delattr(drawing, "made")  # the first import is under way
        assert desktop_agent.drawings() is None
    assert world.child.killed == 0
    await world.draw(LINE)
    never = asyncio.Event()
    world.child.stopping = never.wait
    monkeypatch.setattr(drawing, "GONE_SECS", 0.01)  # flake-ok: the child never exits
    await asyncio.to_thread(desktop_agent.acting)
    # The kill does not wait for the loop, which has not ended it yet.
    assert world.child.killed == 1 and world.child.up and world.drawings.shown == ()
    never.set()
    await world.settle()
    assert not world.child.up

    def waited(_self: Any, _timeout: Any = None) -> Any:
        raise AssertionError("it waited")

    monkeypatch.setattr(drawing.Future, "result", waited)
    desktop_agent.acting()


@pytest.mark.asyncio
async def test_an_end_on_a_closed_loop_is_quiet(world) -> None:
    await world.draw(LINE)
    gone = asyncio.new_event_loop()
    gone.close()
    world.drawings._loop = gone
    assert world.drawings.end("the gateway ends") is None


@pytest.mark.asyncio
async def test_window_items_go_with_the_window(world, editor) -> None:
    await world.draw(RING, app="Editor")
    world.screen = replace(SCREEN, windows=(OTHER,))
    await world.look()
    assert not world.child.up


@pytest.mark.asyncio
async def test_an_element_that_is_not_there_is_refused_alone(world, editor) -> None:
    items = [{**RING, "element": n} for n in (3, 4, 5, 6)]
    answer = await world.draw(*items, app="Editor")
    assert answer["drawn"] == 1
    whys = [r["why"] for r in answer["refused"]]
    assert whys == [drawing.NOT_IN_VIEW] * 2 + ["no element 6"]

    arrow = await world.draw({"kind": "arrow", "element": 3, "from": 4}, app="Editor")
    assert arrow["refused"][0]["why"] == drawing.NOT_IN_VIEW
    assert "name the app" in (await world.draw(RING))["refused"][0]["why"]

    # The window's own two readings may differ as much as a click allows, and no more.
    editor.snap = replace(editor.snap, window_bounds=(200.6, 100.0, 600.0, 400.4))
    assert (await world.draw(RING, app="Editor"))["drawn"] == 1
    editor.snap = replace(editor.snap, window_bounds=(0.0, 0.0, 600.0, 400.0))
    with pytest.raises(drawing.DrawRefused, match="its window is moving"):
        await world.draw(RING, LINE, app="Editor")
    editor.stale = StaleIndex("call computer_get_state first")
    stale = await world.draw(RING, app="Editor")
    assert stale["refused"][0]["why"] == "call computer_get_state first"


def _tree(*rows: "tuple[str, ...]", top: float = 50.0) -> "tuple[ElementRec, ...]":
    """A list as macOS lists it: untitled rows, each with its cells' texts and a button."""
    out = [ElementRec(0, "AXWindow"), ElementRec(1, "AXTable", depth=1)]
    for n, cells in enumerate(rows):
        y = top + 30.0 * n
        out.append(ElementRec(len(out), "AXRow", depth=2, frame=(10.0, y, 200.0, 24.0)))
        for text in cells:
            cell = ElementRec(len(out), "AXStaticText", value=text, depth=3)
            out.append(replace(cell, frame=(20.0, y, 90.0, 24.0)))
        button = ElementRec(len(out), "AXButton", title="Remove", depth=3)
        out.append(replace(button, frame=(180.0, y, 30.0, 24.0)))
    return tuple(out)


#: A row with two buttons that nothing tells apart, and one with its own name.
PAIR = (
    *_tree(("Kyoto",))[:4],
    ElementRec(4, "AXButton", value="more", depth=3, frame=(150.0, 50.0, 24.0, 24.0)),
    ElementRec(5, "AXButton", title="Remove", depth=3, frame=(180.0, 50.0, 30.0, 24.0)),
)
PAIR = (*PAIR[:3], replace(PAIR[4], index=3), PAIR[4], PAIR[5])
LONG = tuple(f"cell {n}" for n in range(12))
KYOTO, BOTH = _tree(("Kyoto",)), _tree(("Kyoto",), ("Osaka",))
TWINS = _tree(("Kyoto",), ("Kyoto",))
#: What the model was shown, what is there now, which element it named, and whether that one
#: is surely there now, in the same place.
WALKS = {
    "a row": (BOTH, None, 2, True),
    "a text in a row": (BOTH, None, 3, True),
    "a button in a row": (BOTH, None, 4, True),
    "a row that another one took the place of": (BOTH, _tree(("Osaka",), ("Nara",)), 2, False),
    "a row that moved down": (KYOTO, _tree(("Nara",), ("Kyoto",)), 2, False),
    "a button of a row that moved": (KYOTO, _tree(("Nara",), ("Kyoto",)), 4, False),
    "a button of the only row, which is another now": (KYOTO, _tree(("Nara",)), 4, False),
    "a late cell that differs": (_tree((*LONG, "Ann")), _tree((*LONG, "Bob")), 14, False),
    "one of two buttons alike in a row": (PAIR, None, 3, False),
    "the other button of that row": (PAIR, None, 5, True),
    # Two that hold the same: when the first is gone, the second takes its place.
    "one of two rows alike": (TWINS, _tree(("Kyoto",)), 2, False),
    "a button of one of two rows alike": (TWINS, _tree(("Kyoto",)), 4, False),
    "a button of a row that has a twin now": (KYOTO, TWINS, 4, False),
    "a row that says nothing": (_tree(())[:3], None, 2, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(WALKS))
async def test_only_the_element_the_model_was_shown_gets_a_ring(world, editor, case) -> None:
    shown, now, named, sure = WALKS[case]
    editor.snap, editor.now = replace(editor.snap, elements=shown), now
    answer = await world.draw({**RING, "element": named}, app="Editor")
    # The walk takes no picture.
    assert editor.walks and not any(req.want_image for req in editor.walks)
    if not sure:
        assert answer["drawn"] == 0
        assert "call computer_get_state again" in answer["refused"][0]["why"]
        return
    at = shown[named].frame
    x, y, wide, high = world.drawings.shown[0].mark.rect
    assert (x + wide / 2, y + high / 2) == pytest.approx(
        (200 + at[0] + at[2] / 2, 100 + at[1] + at[3] / 2), abs=3
    )


WIN = ElementRec(0, "AXWindow")
NOTE = ElementRec(1, "AXStaticText", value="Kyoto", depth=1)
LAST = ElementRec(2, "AXStaticText", value="Osaka", depth=1)
SAVE = ElementRec(3, "AXButton", title="Save", depth=1, frame=(500.0, 340.0, 80.0, 24.0))
WHOLE = (WIN, NOTE, SAVE, LAST)


BAR = ElementRec(7, "AXToolbar", depth=1)
PANE = ElementRec(8, "AXScrollArea", title="Details", depth=1)
IN = replace(SAVE, depth=2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shown, now, drawn",
    [
        (WHOLE, None, 1),
        # The same place and the same name, so also with another index and another frame.
        (WHOLE, (WIN, NOTE, replace(SAVE, index=9, frame=(5.0, 5.0, 9.0, 9.0)), LAST), 1),
        # What a neighbour says does not count, for or against.
        (WHOLE, (WIN, replace(NOTE, value="Nara"), SAVE, LAST), 1),
        ((WIN, NOTE, replace(SAVE, title="")), None, 0),
        # Another place among its siblings.
        (WHOLE, (WIN, NOTE, LAST, SAVE), 0),
        (WHOLE, (WIN, SAVE, LAST), 0),
        # It left the toolbar, and the pane beside it has one now.
        ((WIN, BAR, IN, PANE), (WIN, BAR, PANE, IN), 0),
        ((WIN, PANE, IN), (WIN, replace(PANE, title="More"), IN), 0),
        ((WIN, PANE, IN), None, 1),
        (WHOLE, (WIN, NOTE, ElementRec(4, "AXRow", depth=1), IN, LAST), 0),
        (WHOLE, (WIN, NOTE, LAST), 0),
        (WHOLE, (WIN, NOTE, replace(SAVE, title="Delete"), LAST), 0),
        (WHOLE, (WIN, NOTE, replace(SAVE, role="AXLink"), LAST), 0),
        # Two alike side by side, then or now, which nothing tells apart.
        ((*WHOLE, replace(SAVE, index=4)), None, 0),
        (WHOLE, (*WHOLE, replace(SAVE, index=4)), 0),
    ],
)
async def test_an_element_is_known_by_its_place_and_its_own_name(
    world, editor, shown, now, drawn
) -> None:
    editor.snap, editor.now = replace(editor.snap, elements=shown), now
    assert (await world.draw(RING, app="Editor"))["drawn"] == drawn


def _scrolled(
    y: float, area: Any = (0.0, 100.0, 600.0, 200.0), *, head: bool = False
) -> "tuple[ElementRec, ...]":
    """A list in a scroll area, with one row at *y*, and a button outside it."""
    row = (10.0, y, 200.0, 24.0)
    return (
        replace(WIN, frame=(0.0, 0.0, 600.0, 400.0)),
        ElementRec(1, "AXScrollArea", depth=1, frame=area),
        # Its own frame is as long as all its rows.
        ElementRec(2, "AXTable", depth=2, frame=(0.0, y - 500.0, 600.0, 2000.0)),
        ElementRec(3, "AXRow", depth=3, frame=row),
        ElementRec(4, "AXStaticText", value="Kyoto", depth=4, frame=row),
        ElementRec(6, "AXColumn", depth=3, frame=(0.0, y - 500.0, 600.0, 2000.0)),
        # The walk leaves the header's own group out, and lists its button in its place.
        *(
            [ElementRec(7, "AXButton", title="Name", depth=3, frame=(0.0, 100.0, 600.0, 28.0))]
            * head
        ),
        ElementRec(5, "AXButton", title="Save", depth=1, frame=(500.0, 340.0, 80.0, 24.0)),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "walk, seen",
    [
        (_scrolled(150.0), True),
        # Scrolled up behind the header, and down below the area: still inside the window.
        (_scrolled(70.0), False),
        (_scrolled(310.0), False),
        # Its middle counts, not an edge.
        (_scrolled(95.0), True),
        (_scrolled(80.0), False),
        # Inside the area, and behind the header that the area shows over its rows.
        (_scrolled(105.0, head=True), False),
        (_scrolled(150.0, head=True), True),
        # A container that says no frame is passed over.
        (_scrolled(70.0, None), True),
    ],
)
async def test_an_element_that_is_scrolled_out_of_view_gets_nothing(
    world, editor, walk, seen
) -> None:
    editor.snap = replace(editor.snap, elements=walk)
    items = [{**RING, "element": 4}, {"kind": "arrow", "element": 5, "from": 4}]
    answer = await world.draw(*items, app="Editor")
    assert answer["drawn"] == (2 if seen else 0)
    if not seen:
        assert [r["why"] for r in answer["refused"]] == [drawing.NOT_IN_VIEW] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("place, start", [("display", (144.0, 90.0)), ("window", (260.0, 140.0))])
async def test_in_says_what_the_points_count_from_and_not_whose_the_item_is(
    world, editor, place, start
) -> None:
    arrow = {"kind": "arrow", "element": 3, "points": [[0.1, 0.1]], "in": place}
    await world.draw(arrow, {**RING, "in": "display"}, app="Editor")
    shown, ring = world.drawings.shown
    assert shown.mark.strokes[0][0] == pytest.approx(start)
    assert math.dist(shown.mark.strokes[0][-1], (740.0, 452.0)) < 60
    # Both are on the window of their element, so they go with it.
    assert shown.window == ring.window == EDITOR
    world.screen = replace(SCREEN, windows=(OTHER,))
    await world.look()
    assert not world.child.up


@pytest.mark.asyncio
async def test_a_stroke_whose_ghost_would_hide_the_windows_buttons_is_refused(
    world, editor
) -> None:
    """A short line at the buttons of a window in the corner of the display."""
    corner = ds.WindowAt(11, 501, (0.0, 0.0, 600.0, 400.0))
    world.screen = replace(SCREEN, windows=(corner,))
    line = {"kind": "line", "points": [[0.03, 0.03], [0.07, 0.03]]}
    answer = await world.draw(line, {**TEXT, "in": "display"}, app="Editor")
    assert (answer["drawn"], answer["on_screen"]) == (1, 1)
    assert answer["refused"] == [{"item": 1, "why": drawing.UNSIGNED}]


def _toolbar(*icons: str) -> "tuple[ElementRec, ...]":
    """A toolbar as Notes has one: buttons with no title, and a description each. The walk
    keeps the description as the value, and leaves out the group around each button."""
    out = [WIN, ElementRec(1, "AXTable", depth=1), ElementRec(2, "AXToolbar", depth=1)]
    for n, says in enumerate(icons):
        role = "AXMenuButton" if says == "share" else "AXButton"
        at = (300.0 + 40 * n, 8.0, 30.0, 28.0)
        out.append(ElementRec(3 + n, role, value=says, depth=2, frame=at))
    return (*out, ElementRec(90, "AXSearchField", value="Search", depth=2))


ICONS = ("delete", "New Note", "checklist", "table", "attachments", "link", "lock", "share")


@pytest.mark.asyncio
async def test_each_icon_of_a_toolbar_gets_its_own_ring(world, editor) -> None:
    editor.snap = replace(editor.snap, elements=_toolbar(*ICONS))
    rings = [{**RING, "element": 3 + n} for n in range(len(ICONS))]
    answer = await world.draw(*rings, app="Editor")
    assert answer["drawn"] == len(ICONS)
    for n, shown in enumerate(world.drawings.shown):
        x, _y, wide, _high = shown.mark.rect
        assert x + wide / 2 == pytest.approx(200 + 315 + 40 * n, abs=3)
    # Two icons that say the same, and one that changed places since.
    editor.snap = replace(editor.snap, elements=_toolbar("more", "New Note", "more"))
    await world.drawings.clear(DESK)
    same = await world.draw(*rings[:3], app="Editor")
    assert [r["item"] for r in same["refused"]] == [1, 3]
    editor.now = _toolbar("New Note", "more", "more")
    assert (await world.draw(rings[1], app="Editor"))["drawn"] == 0


@pytest.mark.asyncio
async def test_an_index_of_another_window_of_the_app_is_refused(world, editor) -> None:
    editor.last = replace(editor.app, window_id=77).window_key
    answer = await world.draw(RING, LINE, app="Editor")
    assert answer["drawn"] == 1 and answer["refused"][0]["why"] == drawing.OTHER_WINDOW
    editor.last = editor.app.window_key
    assert (await world.draw(RING, app="Editor"))["drawn"] == 1


def test_the_window_read_last_is_known_also_once_it_is_closed() -> None:
    from kiro_crew.computer_use.index import SnapshotIndex

    index, app = SnapshotIndex(), AppRef(name="Editor", pid=501, window_id=11)
    second = replace(app, window_id=12)
    notes = AppRef(name="Notes", pid=9, window_id=5)
    assert index.last_read(app, session_key=DESK) is None
    for read in (app, second, notes):
        index.put(Snapshot(app=read), session_key=DESK)
    index.put(Snapshot(app=app), session_key="dashboard:other")
    assert index.last_read(app, session_key=DESK) == second.window_key
    index.invalidate(second.window_key, session_key=DESK)
    assert index.last_read(app, session_key=DESK) == second.window_key
    index.put(Snapshot(app=app), session_key=DESK)
    assert index.last_read(app, session_key=DESK) == app.window_key
    # Nothing is kept for an app of which no window is kept.
    index.end_turn(session_key=DESK)
    index.put(Snapshot(app=app), session_key="dashboard:other")
    assert list(index._last_read) == [("dashboard:other", app.key)]


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["truncated", "depth_truncated", "narrowed"])
@pytest.mark.parametrize("which", ["shown", "now"])
async def test_a_walk_that_did_not_see_all_proves_nothing(world, editor, cut, which) -> None:
    whole = editor.snap = replace(editor.snap, elements=WHOLE)
    if which == "shown":
        editor.snap = replace(whole, **{cut: True})
        editor.fresh = whole
    else:
        editor.fresh = replace(whole, **{cut: True})
    assert (await world.draw(RING, app="Editor"))["drawn"] == 0


@pytest.mark.asyncio
async def test_a_window_that_changed_since_the_model_saw_it_gets_no_ring(world, editor) -> None:
    editor.snap = replace(editor.snap, elements=WHOLE)
    editor.fresh = editor.snap
    editor.snap = replace(editor.snap, window_bounds=(200.0, 100.0, 600.0, 380.0))
    assert (await world.draw(RING, LINE, app="Editor"))["drawn"] == 1


@pytest.mark.asyncio
async def test_a_window_that_cannot_be_walked_again_gets_no_ring(world, editor) -> None:
    editor.snapshot = lambda app, req: DriverResult(ok=False, text="busy")  # type: ignore[method-assign]
    assert (await world.draw(RING, LINE, app="Editor"))["drawn"] == 1


@pytest.mark.asyncio
async def test_an_app_the_tools_may_not_touch_is_not_drawn_on(world, editor, monkeypatch) -> None:
    from kiro_crew.computer_use import policy

    with pytest.raises(drawing.DrawRefused, match="no app Nope"):
        await world.draw(LINE, app="Nope")
    monkeypatch.setattr(policy, "check_app", lambda *a, **k: "that app is off limits")
    with pytest.raises(drawing.DrawRefused, match="off limits"):
        await world.draw(LINE, app="Editor")
    monkeypatch.setattr(policy, "check_app", lambda *a, **k: None)
    editor.app = replace(editor.app, window_id=99)
    with pytest.raises(drawing.DrawRefused, match="no window on the screen"):
        await world.draw(LINE, app="Editor")
    editor.resolve_app = lambda name: 1 / 0  # type: ignore[method-assign, assignment, return-value]
    with pytest.raises(drawing.DrawRefused, match="could not be read"):
        await world.draw(LINE, app="Editor")
    assert world.child.scenes == []


# ── reading the screen ──


def _row(
    number: int, pid: int, layer: int = 0, bounds: Any = (0, 0, 10, 10), alpha: Any = 1.0
) -> Any:
    return macos_ffi.WindowInfo(number, pid, f"owner{pid}", "", layer, bounds, alpha)


def _unread(pid: int) -> Any:
    return replace(_row(1, pid, bounds=None), unread=True)


@pytest.fixture
def mac(monkeypatch) -> Any:
    facts = SimpleNamespace(
        rows=[_row(1, 9, 25), _row(2, 10), _row(3, 11, alpha=0.0)],
        displays={7: MAIN},
        locked=False,
        paths={9: "/System/x/WindowServer", 10: "/Applications/Editor.app/Contents/MacOS/Editor"},
        sharing=frozenset(),
        idle={},
        secure=lambda: False,
    )
    monkeypatch.setattr(macos_ffi, "seconds_since_input", lambda kind: facts.idle.get(kind, 60.0))
    monkeypatch.setattr(macos_keyboard_layout, "secure_entry", lambda: facts.secure())
    monkeypatch.setattr(macos_ffi, "active_displays", lambda: facts.displays)
    monkeypatch.setattr(macos_ffi, "session_screen_locked", lambda: facts.locked)
    monkeypatch.setattr(macos_ffi, "executable_path", lambda pid: facts.paths.get(pid, ""))
    monkeypatch.setattr(
        point_guard_macos,
        "on_screen_windows",
        lambda *, titles: tuple(facts.rows) if titles is False else 1 / 0,
    )
    monkeypatch.setattr(point_guard_macos, "sharing_indicator_ids", lambda rows: facts.sharing)
    return facts


def test_the_screen_has_the_normal_windows_that_can_be_seen(mac) -> None:
    screen = ds.read()
    assert (screen.displays, screen.ids) == ((MAIN,), (7,))
    assert not (screen.prompt or screen.locked or screen.settings)
    assert screen.windows == (ds.WindowAt(2, 10, (0, 0, 10, 10)),)
    mac.sharing = frozenset({2})
    assert ds.read().windows == ()


PROMPTS = [
    "CoreServices/UserNotificationCenter.app/Contents/MacOS/UserNotificationCenter",
    "CoreServices/NetAuthAgent.app/Contents/MacOS/NetAuthAgent",
    "CoreServices/CoreServicesUIAgent.app/Contents/MacOS/CoreServicesUIAgent",
    "Frameworks/Security.framework/Versions/A/MachServices/SecurityAgent.bundle/SecurityAgent",
    "CoreServices/SomethingNew.app/Contents/MacOS/SomethingNew",
    "CoreServices/AirPlayUIAgent.app/Contents/MacOS/AirPlayUIAgent",
    "Frameworks/QuickLookUI.framework/Versions/A/XPCServices/QuickLookUIService.xpc/QuickLookUIService",
    "CoreServices/Applications/Keychain Access.app/Contents/MacOS/Keychain Access",
    "/System/Applications/Utilities/Keychain Access.app/Contents/MacOS/Keychain Access",
    "/System/Applications/Passwords.app/Contents/MacOS/Passwords",
    "/System/Applications/Passwords.app/Contents/PlugIns/Fill.appex/Contents/MacOS/Fill",
    "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Passwords.app/Contents/MacOS/Passwords",
    "/System/Applications/Utilities/Migration Assistant.app/Contents/MacOS/Migration Assistant",
    "/System/Applications/Siri.app/Contents/MacOS/Siri",
    "CoreServices/Applications/Ticket Viewer.app/Contents/MacOS/Ticket Viewer",
    "CoreServices/Applications/Directory Utility.app/Contents/MacOS/Directory Utility",
]
BIG = (0, 0, 420, 200)


@pytest.mark.parametrize("name", PROMPTS)
@pytest.mark.parametrize("layer", [0, 8, 1000])
def test_a_prompt_is_known_by_its_program_on_any_layer(mac, name, layer) -> None:
    mac.rows.append(_row(4, 12, layer, BIG))
    mac.paths[12] = name if name.startswith("/") else f"/System/Library/{name}"
    assert ds.read().prompt
    # One that shows nothing, or has no room for a question.
    for hidden in (_row(4, 12, layer, BIG, alpha=0.0), _row(4, 12, layer, (0, 0, 30, 30))):
        mac.rows[-1] = hidden
        assert not ds.read().prompt


@pytest.mark.parametrize(
    "path",
    [
        "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder",
        "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock",
        "/System/Library/CoreServices/ControlCenter.app/Contents/MacOS/ControlCenter",
        "/System/Applications/Notes.app/Contents/MacOS/Notes",
        "/System/Applications/Utilities/Screen Sharing.app/Contents/MacOS/Screen Sharing",
        "/System/Volumes/Preboot/Cryptexes/App/System/Applications/Safari.app/Contents/MacOS/Safari",
        "/System/Library/Input Methods/SCIM.app/Contents/MacOS/SCIM",
        "/Applications/Some.app/Contents/MacOS/SecurityAgent",
        *[f"{path}Contents/MacOS/x" for path in ds.UTILITIES],
    ],
)
def test_an_ordinary_program_is_no_prompt(mac, path) -> None:
    mac.rows.append(_row(4, 12, 0, BIG))
    mac.paths[12] = path
    assert not ds.read().prompt


def test_every_window_covers_but_the_desktops_own_and_kiro_crews(mac) -> None:
    import os

    mac.paths[12] = "/Applications/Editor.app/Contents/MacOS/Editor"
    mac.paths[os.getppid()] = "/Applications/Kiro Crew.app/Contents/MacOS/Kiro Crew"
    mac.rows = [
        _row(5, os.getppid(), 3, BIG),
        _row(6, 12, 8, BIG),
        _row(1, 9, 25, BIG),
        _row(7, os.getppid(), 0, BIG),
        _row(2, 10, 0, BIG),
    ]
    assert [(w.window_id, w.layer) for w in ds.read().windows] == [(6, 8), (7, 0), (2, 0)]


def test_a_window_whose_place_cannot_be_read_covers_all_below_it(mac) -> None:
    mac.rows = [_row(2, 10, bounds=(0, 0, 90, 90)), _unread(10), _row(5, 10, bounds=(0, 0, 50, 50))]
    screen = ds.read()
    front, unread, below = screen.windows
    mark = _mark((10.0, 10.0, 20.0, 5.0))
    assert ds.why_not(mark, front, screen) == ""
    assert ds.why_not(mark, below, screen) == ds.WHY_COVERED
    # And nothing is known to be on it.
    assert unread.bounds == ds.EVERYWHERE


def test_a_window_whose_program_cannot_be_read_counts_as_a_prompt(mac) -> None:
    # Its shown name does not help: macOS translates it.
    mac.rows.append(macos_ffi.WindowInfo(4, 12, "Notes", "", 0, BIG))
    assert ds.read().prompt


def test_system_settings_is_known_by_its_place_on_the_system_volume(mac) -> None:
    mac.rows += [_row(5, 13, 0, (1, 2, 3, 4)), _row(6, 14, 0, (5, 6, 7, 8))]
    mac.paths[13] = "/System/Applications/System Settings.app/Contents/MacOS/System Settings"
    mac.paths[14] = "/Users/x/System Settings.app/Contents/MacOS/System Settings"
    assert ds.read().settings == ((1, 2, 3, 4),)


@pytest.mark.parametrize("locked, answer", [(True, True), (None, True), (False, False)])
def test_a_lock_that_is_not_known_to_be_open_is_locked(mac, locked, answer) -> None:
    mac.locked = locked
    assert ds.read().locked is answer


@pytest.mark.parametrize(
    "change",
    [
        {"displays": {}},
        {"rows": []},
        {"rows": [_unread(13)]},
        {"rows": [_unread(14)]},
        {"rows": None},
    ],
)
def test_a_screen_that_cannot_be_read_whole_is_no_screen(mac, change) -> None:
    mac.paths[13] = "/System/Applications/System Settings.app/Contents/MacOS/System Settings"
    mac.paths[14] = "/System/Library/CoreServices/Asks.app/Contents/MacOS/Asks"
    vars(mac).update(change)
    with pytest.raises(ds.ScreenUnreadable):
        ds.read()


def test_a_window_of_no_size_does_not_stop_a_drawing(mac) -> None:
    mac.paths[14] = "/System/Library/CoreServices/Asks.app/Contents/MacOS/Asks"
    mac.rows += [_row(4, 10, bounds=None), _row(5, 14, bounds=None)]
    assert len(ds.read().windows) == 1


def test_a_rectangle_is_on_the_display_that_holds_its_middle() -> None:
    assert ds.display_of((1300, 10, 400, 10), (MAIN, SIDE)) == SIDE
    assert ds.display_of((1300, 10, 200, 10), (MAIN, SIDE)) == MAIN
    assert ds.display_of((-500, 10, 520, 10), (MAIN, SIDE)) == MAIN
    assert ds.display_of((9000, 10, 5, 5), (MAIN, SIDE)) is None


@pytest.mark.parametrize(
    "error, sizes, answer",
    [
        (0, [(0, 0, 9, 9), (9, -5, 8, 6)], {0: (0, 0, 9, 9), 1: (9, -5, 8, 6)}),
        (1001, [(0, 0, 1440, 900)], {}),
        (0, [(0, 0, 1440, 900), (0, 0, 0, 0)], {}),
        (0, [], {}),
    ],
)
def test_the_displays_are_all_read_or_none(monkeypatch, error, sizes, answer) -> None:
    def listed(_most: int, ids: Any, count: Any) -> int:
        for index in range(len(sizes)):
            ids[index] = index
        count._obj.value = len(sizes)
        return error

    def bounds(display: int) -> Any:
        x, y, width, height = sizes[display]
        return macos_ffi.CGRect(macos_ffi.CGPoint(x, y), macos_ffi.CGSize(width, height))

    cg = SimpleNamespace(CGGetActiveDisplayList=listed, CGDisplayBounds=bounds)
    monkeypatch.setattr(macos_ffi, "_frameworks", lambda: SimpleNamespace(cg=cg))
    assert macos_ffi.active_displays() == answer


# ── the person's own scroll or click ──


@pytest.mark.asyncio
async def test_a_scroll_or_a_click_takes_the_marks_on_windows_down(world, editor) -> None:
    world.screen = replace(SCREEN, touched_at=90.0, at=100.0)
    await world.draw(RING, {**TEXT, "in": "display"}, app="Editor")
    # The one before the drawing, read again later: they stay.
    world.screen = replace(world.screen, at=100.25)
    await world.look()
    assert len(world.drawings.shown) == 2
    world.screen = replace(SCREEN, touched_at=100.4, at=100.5)
    await world.look()
    assert [s.id for s in world.drawings.shown] == ["1.2"] and world.last == ["1.2"]


@pytest.mark.asyncio
async def test_a_scroll_while_it_is_made_refuses_the_ring(world, editor) -> None:
    world.screen = replace(SCREEN, touched_at=100.1, at=100.2)
    # The route noted the call at 100, and got to it only at 100.15.
    call, world.now = world.drawings.begin(), 100.15
    answer = await world.draw(RING, {**TEXT, "in": "display"}, app="Editor", call=call)
    assert answer["drawn"] == 1 and answer["refused"][0]["why"] == drawing.TOUCHED


@pytest.mark.parametrize("kind", [1, 3, 10, 22, 25])
def test_the_screen_says_when_the_person_last_did_something(mac, monkeypatch, kind) -> None:
    """A mouse button, a key or the wheel: Page Down scrolls as well as the wheel does."""
    monkeypatch.setattr(ds, "time", SimpleNamespace(monotonic=lambda: 100.0))
    mac.idle = {kind: 0.5}
    screen = ds.read()
    assert (screen.at, screen.touched_at) == (100.0, 99.5)


def test_a_slow_read_is_as_old_as_its_first_look(mac, monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr(ds, "time", SimpleNamespace(monotonic=lambda: now[0]))
    look = ds.macos_ffi.active_displays

    def slow():
        now[0] += 0.6
        return look()

    monkeypatch.setattr(ds.macos_ffi, "active_displays", slow)
    mac.idle = {22: 0.1}
    screen = ds.read()
    assert screen.at == 100.0
    assert screen.touched_at == pytest.approx(100.5)


@pytest.mark.parametrize("on", [True, False])
def test_the_screen_says_whether_secure_entry_is_on(mac, on) -> None:
    mac.secure = lambda: on
    assert ds.read().secure is on


@pytest.mark.parametrize("broken", ["idle", "secure"])
def test_what_cannot_be_read_is_no_screen(mac, broken) -> None:
    setattr(mac, broken, None)
    with pytest.raises(ds.ScreenUnreadable):
        ds.read()


# ── the ghost ──


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [LINE, TEXT], ids=["line", "text"])
async def test_the_ghost_of_a_display_item_is_never_hidden(world, item) -> None:
    await world.draw(item)
    (shown,) = world.drawings.shown
    ghost = shown.sign.rect if shown.sign else shown.mark.rect[:2] + (20.0, 40.0)
    over = ds.WindowAt(13, 503, (ghost[0], ghost[1], 14.0, 24.0))
    # An ordinary window is under the drawing, and an inspector is over it.
    world.screen = replace(SCREEN, windows=(over, EDITOR))
    await world.look()
    assert world.child.up
    world.screen = replace(SCREEN, windows=(replace(over, layer=3), EDITOR))
    await world.look()
    assert not world.child.up
    answer = await world.draw(item)
    # A line gets its ghost elsewhere; a text carries its own.
    assert answer["drawn"] == (1 if item is LINE else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "points, drawn",
    [
        ([[0.99, 0.9], [0.99, 0.1]], 1),
        # Its middle bows into the next display; its width goes past the edge.
        ([[0.9999, 0.9], [0.9999, 0.1]], 0),
        ([[0.0, 0.5], [0.4, 0.5]], 0),
        ([[0.01, 0.5], [0.4, 0.5]], 1),
    ],
)
async def test_a_stroke_lies_wholly_on_its_display(world, points, drawn) -> None:
    answer = await world.draw({"kind": "line", "points": points})
    assert answer["drawn"] == drawn


@pytest.mark.asyncio
async def test_a_line_of_a_window_that_misses_the_display_is_refused(world, editor) -> None:
    """The rectangle around it touches the corner of the display, and the line does not."""
    low = ds.WindowAt(11, 501, (1100.0, 700.0, 600.0, 500.0))
    world.screen = replace(SCREEN, windows=(low,), displays=(MAIN,), ids=(1,))
    line = {"kind": "line", "points": [[0.467, 0.8], [0.917, 0.3]]}
    answer = await world.draw(line, app="Editor")
    assert answer["drawn"] == 0 and "past the edge" in answer["refused"][0]["why"]


@pytest.mark.asyncio
async def test_the_ghost_is_kept_and_judged_with_its_stroke(world, editor) -> None:
    await world.draw(RING, app="Editor")
    (ring,) = world.drawings.shown
    assert ring.sign is not None and world.last == ["g1.1", "1.1"]
    ghost = ring.sign.rect
    # Over the ghost alone: it goes, and stands on the other side.
    over = ds.WindowAt(13, 503, (ghost[0], ghost[1], 10.0, 10.0))
    assert not di.covers(over.bounds, ring.mark)
    world.screen = replace(SCREEN, windows=(over, EDITOR))
    await world.look()
    assert not world.child.up
    await world.draw(RING, app="Editor")
    (again,) = world.drawings.shown
    assert again.sign is not None and not di.covers(over.bounds, again.sign)


@pytest.mark.asyncio
async def test_a_stroke_with_no_place_for_its_ghost_is_refused(world, editor) -> None:
    await world.draw(RING, app="Editor")
    x, y, wide, high = world.drawings.shown[0].mark.rect
    # A window all around the button, but for the ring itself.
    frame = [
        ds.WindowAt(21, 503, (x - 80, y - 80, wide + 160, 79)),
        ds.WindowAt(22, 503, (x - 80, y + high + 1, wide + 160, 79)),
        ds.WindowAt(23, 503, (x - 80, y - 80, 79, high + 160)),
        ds.WindowAt(24, 503, (x + wide + 1, y - 80, 79, high + 160)),
    ]
    world.screen = replace(SCREEN, windows=(*frame, EDITOR))
    answer = await world.draw(RING, {**TEXT, "in": "display"}, app="Editor")
    assert answer["drawn"] == answer["on_screen"] == 1
    assert answer["refused"] == [{"item": 1, "why": drawing.UNSIGNED}]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ring", "arrow", "text"])
async def test_a_mark_never_points_at_what_is_hidden(world, editor, kind) -> None:
    item = {"kind": kind, "element": 3, **({"text": "here"} if kind == "text" else {})}
    # Inside the button (700, 440, 80 x 24), and clear of what is drawn.
    over = ds.WindowAt(13, 503, (735.0, 448.0, 8.0, 8.0))
    await world.draw(item, app="Editor")
    assert not di.covers(over.bounds, replace(world.drawings.shown[0].mark, near=()))
    world.screen = replace(SCREEN, windows=(over, EDITOR))
    await world.look()
    assert not world.child.up
    answer = await world.draw(item, app="Editor")
    assert answer["refused"] == [{"item": 1, "why": ds.WHY_COVERED}]


@pytest.mark.asyncio
async def test_a_stroke_that_can_not_be_signed_leaves_the_end_as_it_is(world, editor) -> None:
    await world.draw({**TEXT, "in": "display"}, app="Editor", seconds=60)
    wide = {"kind": "line", "points": [[0.05, 0.5], [0.95, 0.5]]}
    # Windows over all of the editor but a slit for the line.
    slit = [
        ds.WindowAt(21, 503, (0.0, 0.0, 1440.0, 292.0)),
        ds.WindowAt(22, 503, (0.0, 308.0, 1440.0, 500.0)),
    ]
    world.screen = replace(SCREEN, windows=(*slit, EDITOR))
    answer = await world.draw(wide, app="Editor", seconds=1)
    assert (answer["drawn"], answer["on_screen"]) == (0, 1) and len(world.child.scenes) == 1
    assert world.drawings._until == 160.0


@pytest.mark.asyncio
async def test_a_window_beside_a_diagonal_arrow_leaves_it(world, editor) -> None:
    arrow = {"kind": "arrow", "points": [[0.1, 0.1], [0.8, 0.9]]}
    inspector = ds.WindowAt(13, 503, (560.0, 110.0, 200.0, 120.0), 3)
    world.screen = replace(SCREEN, windows=(inspector, EDITOR))
    assert (await world.draw(arrow, app="Editor"))["drawn"] == 1
    await world.look()
    assert world.child.up
    world.screen = replace(
        SCREEN, windows=(replace(inspector, bounds=(420.0, 250.0, 200.0, 120.0)), EDITOR)
    )
    await world.look()
    assert not world.child.up
