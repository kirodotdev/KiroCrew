"""``computer_use.desktop_agent.drawing``: placing, the rule, what ends a drawing and what hides it.

The screen reader and the child are fakes; the rule (``drawing_screen_macos.why_not``), the
placing and the watch are real. Each end the module names has a test here, and so has each
thing that hides a drawing for a while, and each that must leave it alone.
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
SCREEN = ds.Screen(displays=(MAIN, SIDE), windows=(EDITOR, OTHER), ids=(1, 2))
DESK = "dashboard:desk"

LINE = {"kind": "line", "points": [[0.1, 0.1], [0.4, 0.1]]}
TEXT = {"kind": "text", "text": "Look here", "points": [[0.1, 0.8]]}
WINDOW_LINE = {**LINE, "in": "window"}


class _Child:
    """The drawing child: whether one runs, and the scenes it was given."""

    def __init__(self) -> None:
        self.scenes: list[dict] = []
        self.up = False
        self.starts = 0
        #: The readings it was told that what is shown is still right by.
        self.kept: list[float] = []
        self.keeps = True
        #: Whether the reading it was given last is new enough to show anything on.
        self.seen = True
        #: It was told to end, and does not.
        self.stuck = self.hangs = False
        #: What it answers to a scene in place of how many items it shows, one for each scene.
        self.answers: list[Any] = []
        self.measures = True
        #: Called as a new process starts, as a scene is being shown and while a text is measured.
        self.starting: Any = lambda: None
        self.showing: Any = lambda: None
        self.measuring: Any = lambda: None

    @property
    def running(self) -> bool:
        return self.up

    async def start(self) -> bool:
        if self.up:
            return self.stuck
        self.up, self.starts = True, self.starts + 1
        self.starting()
        return True

    async def show(self, scene: dict) -> Any:
        self.scenes.append(scene)
        self.showing()
        for _ in range(5):  # what another thread asks for meanwhile comes in
            await asyncio.sleep(0)
        has = self.answers.pop(0) if self.answers else len(scene["items"]) if self.up else None
        return None if has is None else (has, self.seen)

    async def measure(self, texts: Any) -> Any:
        going = self.measuring()
        if going is not None:
            await going
        await asyncio.sleep(0)
        if not self.up or not self.measures:
            return None
        return {(t, size): [i * size * 0.6 for i in range(len(t) + 1)] for t, size in texts}

    async def keep(self, at: float) -> Any:
        self.kept.append(at)
        return (1, self.seen) if self.up and self.keeps else None

    async def stop(self) -> bool:
        self.stuck = self.up and self.hangs
        self.up = self.stuck
        return not self.stuck


class _World:
    """The fakes one test moves, and the drawings under test."""

    def __init__(self) -> None:
        self.screen: Any = SCREEN
        self.off = ""
        self.held: "str | None" = None
        #: The run as the hold has it.
        self.run = hold.RunState(state=hold.RUN_RUNNING, session_key=DESK, generation=1)
        self.now = 100.0
        self.child = _Child()
        self.drawings = drawing.Drawings(
            child=self.child, read=self.read, clock=lambda: self.now  # type: ignore[arg-type]
        )
        self.drawings._born = ""  # so that a test can name an item

    def read(self) -> ds.Screen:
        if isinstance(self.screen, Exception):
            raise self.screen
        return replace(self.screen, at=self.now)

    async def look(self) -> bool:
        return await self.drawings.look_again()

    async def draw(self, *items: Any, key: str = DESK, why_off: Any = None, **args: Any) -> dict:
        near, call = args.pop("near_pid", 0), args.pop("call", None)
        return await self.drawings.draw(
            drawing.read_request({"items": list(items), **args}),
            session_key=key,
            call=self.drawings.begin() if call is None else call,
            why_off=why_off or (lambda: self.off),
            refusal=lambda: self.held,
            near_pid=near,
        )

    async def settle(self) -> None:
        """Until the end that was asked for last is done."""
        if self.drawings._ending is not None:
            await asyncio.wrap_future(self.drawings._ending)

    @property
    def last(self) -> list[str]:
        return [item["id"] for item in self.child.scenes[-1]["items"]]

    @property
    def on(self) -> list[str]:
        """The items on the screen now, without their ghosts."""
        return (
            [name for name in self.last if name[0] != "g"]
            if self.child.up and self.child.scenes
            else []
        )

    @property
    def over(self) -> bool:
        """Nothing is kept, and its process has ended."""
        return not self.child.up and self.drawings.shown == ()


class _LoopClock:
    """The clock of the running loop, which moves only when the test says so."""

    def __init__(self, monkeypatch: Any) -> None:
        self.loop, self.begun = asyncio.get_running_loop(), asyncio.Event()
        self.now = self.loop.time()
        monkeypatch.setattr(self.loop, "time", lambda: self.now)

    def begins(self) -> None:
        """A read says on its worker that it has begun."""
        self.loop.call_soon_threadsafe(self.begun.set)

    async def runs_out(self, going: Any) -> Any:
        """What *going* gives, whose read has begun and does not end in its time."""
        work = asyncio.ensure_future(going)
        await self.begun.wait()
        while not work.done():
            self.now += drawing.READ_SECS
            await asyncio.sleep(0)
        return await work


@pytest.fixture
def running(monkeypatch) -> None:
    run = hold.RunState(state=hold.RUN_RUNNING, session_key=DESK, generation=1)
    monkeypatch.setattr(hold, "get_hold", lambda: SimpleNamespace(snapshot=lambda: run))


@pytest.fixture
def world(monkeypatch) -> Any:
    monkeypatch.setattr(drawing, "redact_via_context", lambda text: text.replace("s3cret", "[R]"))
    # The watch runs when a test calls ``look``.
    monkeypatch.setattr(drawing.Drawings, "_start_watch", lambda self: None)
    made = _World()
    monkeypatch.setattr(drawing, "_shared", made.drawings)
    monkeypatch.setattr(hold, "get_hold", lambda: SimpleNamespace(snapshot=lambda: made.run))
    return made


# ── a call ──


@pytest.mark.asyncio
async def test_a_call_draws_its_items_signs_them_and_says_what_is_shown(world) -> None:
    answer = await world.draw(LINE, {**LINE, "color": "red"}, TEXT)
    assert answer == {
        "drawn": 3,
        "ids": ["1.1", "1.2", "1.3"],
        "on_screen": 3,
        "stays": drawing.STAYS,
        "display": 1,
        "displays": ["1440 x 900", "1000 x 800"],
    }
    # One ghost for the call's strokes; the text carries its own.
    assert world.last == ["g1.1", "1.1", "1.2", "1.3"]
    scene = world.child.scenes[-1]
    assert scene["displays"] == [list(MAIN), list(SIDE)]
    assert {item["until"] for item in scene["items"]} == {None}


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
    {"items": [LINE], "seconds": None},
    {"items": [LINE], "seconds": True},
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
    world.held, world.off = None, "Computer Use is off"
    with pytest.raises(drawing.DrawRefused, match="Computer Use is off"):
        await world.draw(LINE)
    world.off, world.screen = "", ds.ScreenUnreadable("no")
    with pytest.raises(drawing.DrawRefused, match="could not be read"):
        await world.draw(LINE)
    assert world.child.scenes == [] and world.drawings.shown == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [0, 1, None])
async def test_a_child_that_does_not_show_it_all_is_started_again_once(world, answer) -> None:
    world.child.answers = [answer]
    assert (await world.draw(LINE, LINE))["drawn"] == 2
    assert world.child.starts == 2 and world.on == ["1.1", "1.2"]
    # Twice is a failure, and the answer says so. What was there before it is kept.
    world.child.answers = [answer, answer]
    with pytest.raises(drawing.DrawRefused, match="could not be shown"):
        await world.draw(TEXT)
    assert not world.child.up and len(world.drawings.shown) == 2
    assert await world.look() and world.on == ["1.1", "1.2"]


# ── the rule ──


def _mark(rect=(300.0, 200.0, 50.0, 20.0), text=False) -> di.Mark:
    lines = (di.TextLine("x", rect),) if text else ()
    ends = (rect[:2], (rect[0] + rect[2], rect[1] + rect[3]))
    return di.Mark("text" if text else "line", (ends,), lines, "red", 2, 18, rect)


def test_nothing_is_shown_beside_a_prompt_or_a_password() -> None:
    assert ds.hides_all(replace(SCREEN, prompt=True)) == ds.WHY_PROMPT
    assert ds.hides_all(replace(SCREEN, secure=True)) == ds.WHY_SECURE
    assert ds.hides_all(SCREEN) == ""


def test_text_is_never_over_system_settings_and_a_stroke_may_be() -> None:
    settings = replace(SCREEN, settings=((310.0, 0.0, 500.0, 500.0),))
    assert ds.why_not(_mark(text=True), None, settings) == ds.WHY_SETTINGS
    assert ds.why_not(_mark(), None, settings) == ""
    assert ds.why_not(_mark((100.0, 200.0, 50.0, 20.0), text=True), None, settings) == ""


def test_a_windows_mark_is_not_there_where_another_window_covers_it() -> None:
    def why(*windows: ds.WindowAt) -> str:
        return ds.why_not(_mark(), EDITOR, replace(SCREEN, windows=windows))

    over = ds.WindowAt(13, 503, (320.0, 190.0, 300.0, 300.0))
    beside = ds.WindowAt(13, 503, (500.0, 190.0, 300.0, 300.0))
    assert why(EDITOR) == why(beside, EDITOR) == why(EDITOR, over) == ""
    # An inspector or a modal panel covers as any window does.
    assert why(over, EDITOR) == why(replace(over, layer=8), EDITOR) == ds.WHY_COVERED


# ── the ends ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, why",
    [
        (lambda w: setattr(w, "off", "Ask Kiro Crew is off"), "Ask Kiro Crew is off"),
        (lambda w: setattr(w, "off", "its chat is closed"), "its chat is closed"),
        (lambda w: setattr(w, "screen", replace(SCREEN, ids=(3, 4))), "its display is gone"),
    ],
    ids=["off", "closed", "another display"],
)
async def test_what_ends_a_drawing_ends_it_and_says_why(world, caplog, change, why) -> None:
    await world.draw(LINE, {**TEXT, "text": "my own words"})
    await world.look()
    assert world.on == ["1.1", "1.2"] and len(world.child.scenes) == 1
    change(world)
    with caplog.at_level("WARNING"):
        await world.look()
    assert world.over
    assert f"desktop agent drawing: 2 items end: {why}" in caplog.messages
    assert "own words" not in caplog.text


HIDES = {
    "prompt": replace(SCREEN, prompt=True),
    "secure entry": replace(SCREEN, secure=True),
    "unreadable": ds.ScreenUnreadable("no"),
    "fault": RuntimeError("no"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("why", sorted(HIDES))
async def test_what_hides_a_drawing_gives_it_back(world, why) -> None:
    await world.draw(LINE, TEXT, seconds=600)
    world.screen, world.now = HIDES[why], world.now + 60
    await world.look()
    assert world.on == [] and world.child.up and len(world.drawings.shown) == 2
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1", "1.2"]
    # It is there at once, and is not drawn as by hand again.
    assert [item["fresh"] for item in world.child.scenes[0]["items"]] == [True] * 3
    assert not any(item["fresh"] for item in world.child.scenes[-1]["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("why, said", [("prompt", ds.WHY_PROMPT), ("secure entry", ds.WHY_SECURE)])
async def test_what_is_drawn_meanwhile_shows_afterwards(world, why, said) -> None:
    world.screen = HIDES[why]
    answer = await world.draw(LINE)
    assert answer["drawn"] == 1 and answer["hidden"].startswith(said)
    assert answer["on_screen"] == 0
    assert world.on == [] and all(scene["items"] == [] for scene in world.child.scenes)
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1"] and world.child.scenes[-1]["items"][0]["fresh"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["ended", "says no"])
async def test_a_child_that_is_gone_is_started_again_with_what_was_there(world, how) -> None:
    await world.draw(LINE, TEXT)
    if how == "ended":
        world.child.up = False
    else:
        world.child.answers, world.screen = [None], replace(SCREEN, displays=(SIDE, MAIN))
    assert await world.look()
    assert world.child.starts == 2 and world.on == ["1.1", "1.2"]


@pytest.mark.asyncio
async def test_no_process_is_started_while_nothing_may_be_seen(world) -> None:
    await world.draw(LINE)
    world.child.up, world.screen = False, replace(SCREEN, secure=True)
    for _ in range(3):
        assert await world.look()
    assert world.child.starts == 1 and not world.child.up and world.drawings.shown
    world.screen = SCREEN
    await world.look()
    assert world.child.starts == 2 and world.on == ["1.1"]


@pytest.mark.asyncio
async def test_the_watch_waits_after_a_child_that_does_not_work(running, monkeypatch) -> None:
    slept: list[float] = []
    made, pause = _World(), asyncio.sleep
    monkeypatch.setattr(drawing.Drawings, "_start_watch", lambda self: None)
    await made.draw(LINE, seconds=15)

    async def sleep(seconds: float) -> None:
        if not seconds:
            return await pause(0)
        slept.append(seconds)
        if len(slept) == 1:
            made.child.up, made.child.answers = False, [None, None]
        elif len(slept) == 3:
            made.now += 15

    monkeypatch.setattr(drawing.asyncio, "sleep", sleep)  # flake-ok: the fake yields for real
    await made.drawings._run_watch()
    assert slept == [drawing.WATCH_SECS, drawing.RETRY_SECS, drawing.WATCH_SECS] and made.over


@pytest.mark.asyncio
async def test_a_fault_of_a_look_hides_the_drawing_until_the_next_one(world, monkeypatch) -> None:
    monkeypatch.setattr(drawing, "WATCH_SECS", 0)
    await world.draw(LINE, seconds=15)
    rule, fault = ds.why_not, iter([True])

    def broken(*args: Any) -> str:
        if next(fault, False):
            raise ValueError("no")
        assert not world.child.up or world.child.starts == 2
        return rule(*args)

    monkeypatch.setattr(ds, "why_not", broken)
    watch = asyncio.ensure_future(world.drawings._run_watch())
    await async_wait_until(lambda: world.child.starts == 2 and world.on == ["1.1"])
    world.now += 15
    await asyncio.wait_for(watch, default_timeout())
    assert world.over


@pytest.mark.asyncio
async def test_a_read_that_hangs_hides_it_and_holds_one_worker(world, monkeypatch) -> None:
    await world.draw(LINE)
    clock, release, reads = _LoopClock(monkeypatch), threading.Event(), []

    def hang() -> ds.Screen:
        reads.append(1)
        clock.begins()
        release.wait(default_timeout())
        return SCREEN

    monkeypatch.setattr(world.drawings, "_read", hang)
    try:
        for _ in range(3):
            await clock.runs_out(world.look())
        assert world.on == [] and world.drawings.shown and reads == [1]
    finally:
        release.set()
    monkeypatch.setattr(world.drawings, "_read", world.read)
    await world.look()
    assert world.on == ["1.1"]


@pytest.mark.asyncio
async def test_a_reading_that_comes_too_late_still_ends_what_was_turned_off(
    world, monkeypatch
) -> None:
    """The switch was off as the reading began, and is on again before the next one."""
    await world.draw(LINE)
    clock, release = _LoopClock(monkeypatch), threading.Event()

    def slow() -> ds.Screen:
        clock.begins()
        release.wait(default_timeout())
        return SCREEN

    monkeypatch.setattr(world.drawings, "_read", slow)
    world.off = "Ask Kiro Crew is off"
    await clock.runs_out(world.look())
    assert world.on == [] and world.drawings.shown
    monkeypatch.setattr(world.drawings, "_read", world.read)
    world.off = ""
    release.set()
    await world.look()
    assert world.over


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["between looks", "in a read"])
async def test_a_gateway_that_stalls_for_three_seconds_leaves_the_drawing(
    running, monkeypatch, when
) -> None:
    """The watch, over a loop that does nothing for longer than any wait it has."""
    monkeypatch.setattr(drawing, "redact_via_context", lambda text: text)
    clock, child = _LoopClock(monkeypatch), _Child()
    goes_on, over = threading.Event(), threading.Event()
    goes_on.set()

    def read() -> ds.Screen:
        clock.begins()
        goes_on.wait(default_timeout())
        over.set()
        return SCREEN

    drawings = drawing.Drawings(child=child, read=read, clock=lambda: clock.now)  # type: ignore[arg-type]
    look, looked = drawings.look_again, asyncio.Queue()

    async def look_again() -> bool:
        try:
            return await look()
        finally:
            looked.put_nowait(None)  # the watch's next pause begins before anybody reads this

    monkeypatch.setattr(drawings, "look_again", look_again)
    await drawings.draw(
        drawing.read_request({"items": [LINE], "seconds": 60}),
        session_key=DESK,
        call=drawings.begin(),
        why_off=lambda: "",
        refusal=lambda: None,
    )
    await asyncio.sleep(0)  # the watch's first pause begins
    try:
        if when == "in a read":
            for one in (clock.begun, goes_on, over):
                one.clear()
            clock.now += drawing.WATCH_SECS
            await clock.begun.wait()
            goes_on.set()
            assert over.wait(default_timeout())  # the read ends, and the loop does nothing yet
        for looks, passed in enumerate((3, drawing.WATCH_SECS, drawing.WATCH_SECS), 1):
            clock.now += passed
            await looked.get()
            # Not even hidden for a moment: the one scene is all that was ever sent.
            assert len(drawings.shown) == 1 and len(child.scenes) == child.starts == 1
            assert len(child.kept) == looks
    finally:
        await drawings.shutdown()


@pytest.mark.asyncio
async def test_a_text_waits_while_system_settings_is_there_and_a_stroke_does_not(world) -> None:
    await world.draw(LINE, TEXT, seconds=60)
    world.screen = replace(SCREEN, settings=(MAIN,))
    await world.look()
    assert world.on == ["1.1"]
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1", "1.2"]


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
async def test_with_no_time_it_stays_until_it_is_cleared(world) -> None:
    await world.draw(LINE)
    world.now += 10 * 365 * 86400.0
    await world.look()
    assert world.on == ["1.1"]
    assert await world.drawings.clear(DESK) == 1 and world.over


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [1, 86400, 10**9, 10**400], ids=["1", "day", "years", "huge"])
async def test_a_time_that_is_given_has_no_upper_limit(world, caplog, seconds) -> None:
    answer = await world.draw(LINE, seconds=seconds)
    assert answer["stays"].startswith(f"for {seconds} seconds, or if sooner until screen_clear")
    if seconds > 10**9:
        assert world.child.scenes[-1]["items"][0]["until"] is None
        return
    world.now += seconds - 0.5
    await world.look()
    assert world.on == ["1.1"]
    world.now += 0.5
    with caplog.at_level("WARNING"):
        await world.look()
    assert world.over
    assert "desktop agent drawing: 1 items end: its time is over" in caplog.messages


@pytest.mark.asyncio
async def test_each_call_gives_its_items_their_own_time(world) -> None:
    await world.draw(TEXT, seconds=20)
    world.now += 3
    await world.draw(LINE, seconds=5)
    ends = {item["id"]: item["until"] for item in world.child.scenes[-1]["items"]}
    assert ends == {"1.1": 120.0, "2.1": 108.0, "g2.1": 108.0}
    world.now = 108.0
    await world.look()
    assert world.on == ["1.1"]
    world.now = 120.0
    await world.look()
    assert world.over


@pytest.mark.asyncio
async def test_the_watch_runs_while_something_is_kept(running, monkeypatch) -> None:
    monkeypatch.setattr(drawing, "WATCH_SECS", 0)
    made = _World()
    await made.draw(LINE)
    watch = made.drawings._watch
    assert watch is not None and not watch.done()
    await made.draw(LINE)
    assert made.drawings._watch is watch
    made.off = "its chat is closed"
    await asyncio.wait_for(watch, default_timeout())
    assert made.over
    made.off = ""
    await made.draw(LINE)
    assert made.drawings._watch is not watch
    await made.drawings.shutdown()


@pytest.mark.asyncio
async def test_clear_says_how_many_there_were(world) -> None:
    assert await world.drawings.clear(DESK) == 0
    await world.draw(LINE, TEXT)
    assert await world.drawings.clear(DESK) == 2
    assert world.over


@pytest.mark.asyncio
async def test_a_clear_of_some_items_leaves_the_others(world) -> None:
    answer = await world.draw(LINE, LINE, TEXT)
    await world.draw(LINE, key="dashboard:other")
    first, _second, third = answer["ids"]
    # The other chat's item is not this one's to clear.
    assert await world.drawings.clear(DESK, frozenset({first, third, "2.1", "9.9"})) == 2
    assert world.on == ["1.2", "2.1"]
    # The ghost of the line that went stands by the one that stayed.
    assert "g1.2" in world.last


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key, left", [("", []), (DESK, ["2.1"]), ("dashboard:none", ["1.1", "2.1"])]
)
async def test_an_end_from_any_thread_takes_a_chats_or_all_down(world, key, left) -> None:
    await world.draw(LINE)
    await world.draw(TEXT, key="dashboard:other")
    thread = threading.Thread(target=desktop_agent.end_drawings, args=("Stop", key))
    thread.start()
    thread.join()
    await world.settle()
    assert world.on == left and world.over is (not left)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["stop", "clear"])
@pytest.mark.parametrize("when", ["read", "start", "measure", "show"])
async def test_an_end_that_lands_while_it_is_made_leaves_nothing(world, when, how) -> None:
    going: list[Any] = []

    def land() -> None:
        if how == "stop":
            world.drawings.end("Stop")
        else:
            going.append(
                asyncio.run_coroutine_threadsafe(world.drawings.clear(DESK), world.drawings._loop)
            )

    if when == "read":
        world.drawings._read = lambda: (land(), SCREEN)[1]  # type: ignore[func-returns-value]
    elif when == "start":
        world.child.starting = land
    elif when == "measure":
        world.child.measuring = land
    else:
        world.child.showing = lambda: (land(), setattr(world.child, "showing", lambda: None))
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)
    await world.settle()
    for one in going:
        await asyncio.wrap_future(one)
    assert world.over


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["clear", "stop"])
async def test_what_came_before_the_call_was_read_still_ends_it(world, how) -> None:
    """The route notes the call first; its caller check and its body come after that."""
    call = world.drawings.begin()
    if how == "clear":
        await world.drawings.clear(DESK)
    else:
        world.drawings.end("Stop")
        await world.settle()
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE, call=call)
    assert world.child.scenes == [] and world.over
    # The next call is a new one.
    assert (await world.draw(LINE))["drawn"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["starting", "measuring"])
async def test_a_switch_turned_off_while_it_is_prepared_is_seen(world, when) -> None:
    setattr(world.child, when, lambda: setattr(world, "off", "Computer Use is off"))
    with pytest.raises(drawing.DrawRefused, match="is off"):
        await world.draw(LINE)
    assert world.child.scenes == [] and not world.child.up


@pytest.mark.asyncio
async def test_the_watch_goes_on_while_a_text_is_measured(world) -> None:
    await world.draw(LINE)
    seen: list[Any] = []

    async def look() -> None:
        world.screen = replace(SCREEN, prompt=True)
        await world.look()
        seen.append(world.on)
        world.screen = SCREEN

    world.child.measuring = look
    assert (await world.draw(TEXT))["on_screen"] == 2
    assert seen == [[]] and world.on == ["1.1", "2.1"]


@pytest.mark.asyncio
async def test_nothing_is_read_for_a_chat_that_may_not_draw(world, editor) -> None:
    world.off = "Computer Use is off"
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
@pytest.mark.parametrize("when", ["measuring", "showing"])
async def test_the_clear_of_another_chat_changes_nothing(world, when) -> None:
    going: list[Any] = []

    def land() -> None:
        setattr(world.child, when, lambda: None)
        going.append(asyncio.ensure_future(world.drawings.clear("dashboard:old")))

    setattr(world.child, when, land)
    assert (await world.draw(LINE))["on_screen"] == 1
    assert await going[0] == 0 and world.on == ["1.1"]


@pytest.mark.asyncio
async def test_no_read_starts_once_the_gateway_stops(world, monkeypatch) -> None:
    from kiro_crew.computer_use import dispatch_pool

    await world.draw(LINE)
    monkeypatch.setattr(dispatch_pool, "shutdown_event", SimpleNamespace(is_set=lambda: True))
    await world.look()
    assert world.on == []
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)


@pytest.mark.asyncio
async def test_a_prompt_that_opens_while_the_child_starts_is_seen(world) -> None:
    world.child.starting = lambda: setattr(world, "screen", replace(SCREEN, prompt=True))
    assert "hidden" in await world.draw(LINE)
    assert world.on == []


@pytest.mark.asyncio
async def test_a_new_item_is_judged_with_the_ones_already_there(world) -> None:
    await world.draw(TEXT)
    world.screen = replace(SCREEN, settings=(MAIN,))
    answer = await world.draw(LINE)
    # The text lies over System Settings now: the same reading hides it, and it is kept.
    assert (answer["drawn"], answer["on_screen"], len(world.drawings.shown)) == (1, 1, 2)
    assert world.on == ["2.1"]


@pytest.mark.asyncio
async def test_a_first_read_that_hangs_is_refused_in_time(world, monkeypatch) -> None:
    clock, release = _LoopClock(monkeypatch), threading.Event()
    monkeypatch.setattr(
        world.drawings, "_read", lambda: clock.begins() or release.wait(default_timeout())
    )
    try:
        with pytest.raises(drawing.DrawRefused, match="could not be read"):
            await clock.runs_out(world.draw(LINE))
    finally:
        release.set()
    assert world.child.scenes == [] and not world.child.up


@pytest.mark.asyncio
async def test_two_chats_draw_beside_each_other_and_clear_their_own(world) -> None:
    await world.draw(LINE, seconds=60)
    answer = await world.draw(TEXT, key="dashboard:new")
    assert answer["on_screen"] == 1 and world.on == ["1.1", "2.1"]
    assert await world.drawings.clear("dashboard:new") == 1 and world.on == ["1.1"]
    assert await world.drawings.clear("dashboard:old") == 0 and world.on == ["1.1"]
    # One chat that is closed takes only its own along.
    await world.draw(TEXT, key="dashboard:new", why_off=lambda: world.off)
    world.drawings.shown = (
        replace(world.drawings.shown[0], why_off=lambda: ""),
        *world.drawings.shown[1:],
    )
    world.off = "its chat is closed"
    await world.look()
    assert world.on == ["1.1"]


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
        await world.draw(
            TEXT, key="dashboard:a", call=call, why_off=lambda: "closed" * (why == "closed")
        )
    assert world.on == [s.id for s in world.drawings.shown] == ["1.1"]


@pytest.mark.asyncio
async def test_clear_waits_until_a_drawing_on_its_way_is_gone(world) -> None:
    """The first scene of the chat has reached the child, and its answer has not come back."""
    going: list[Any] = []

    async def clear() -> int:
        count = await world.drawings.clear(DESK)
        assert world.on == []
        return count

    def show() -> None:
        world.child.showing = lambda: None
        going.append(asyncio.ensure_future(clear()))

    world.child.showing = show
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(LINE)
    assert await going[0] == 1 and world.over


@pytest.mark.asyncio
async def test_the_most_that_may_be_shown_fits_one_command(world) -> None:
    import json

    from kiro_crew.computer_use import annotation_proc

    path = {
        "kind": "path",
        "points": [[0.1 + (i * 0.37) % 0.8, 0.1 + (i * 0.61) % 0.8] for i in range(56)],
    }
    far = (-10000.0, -10000.0, 9999.9, 9999.9)
    world.screen = replace(SCREEN, displays=(far,), ids=(1,))
    for _ in range(2):
        await world.draw(*[path] * 20, seconds=10**9)
    assert len(world.drawings.shown) == di.MAX_SHOWN
    assert len(json.dumps(world.child.scenes[-1])) < annotation_proc.MAX_LINE_BYTES


@pytest.mark.asyncio
async def test_the_gateways_end_takes_it_down(world) -> None:
    await world.draw(LINE)
    await world.drawings.shutdown()
    assert not world.child.up


@pytest.mark.asyncio
async def test_a_failed_read_in_a_second_call_leaves_the_first(world) -> None:
    await world.draw(LINE)
    world.screen = ds.ScreenUnreadable("no")
    with pytest.raises(drawing.DrawRefused, match="could not be read"):
        await world.draw(TEXT)
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["starting", "measuring"])
@pytest.mark.parametrize(
    "change",
    [
        {"generation": 2},  # Pause and Resume, or a new ask
        {"state": hold.RUN_PAUSED},
        {"state": hold.RUN_STOPPED},
        {"state": hold.RUN_IDLE},
    ],
    ids=["resumed", "paused", "stopped", "over"],
)
async def test_a_draw_of_a_run_that_changed_meanwhile_is_not_shown(world, when, change) -> None:
    await world.draw(LINE)
    moved = replace(world.run, **change)
    world.drawings._child.up = False  # so that this call starts one too
    setattr(world.child, when, lambda: setattr(world, "run", moved))
    with pytest.raises(drawing.DrawRefused, match="before it was drawn"):
        await world.draw(TEXT)
    # What was there before it stays.
    await world.look()
    assert world.on == ["1.1"]


@pytest.mark.asyncio
async def test_a_clear_whose_process_does_not_end_says_so(world) -> None:
    await world.draw(LINE)
    world.child.hangs = True
    # And so does the next one, though nothing is kept any more.
    for _ in range(2):
        with pytest.raises(drawing.DrawRefused, match="may still be shown"):
            await world.drawings.clear(DESK)
    world.child.hangs = False
    assert await world.drawings.clear(DESK) == 0 and world.over


@pytest.mark.asyncio
async def test_the_process_is_told_of_each_reading_that_changes_nothing(world) -> None:
    await world.draw(LINE)
    assert world.child.scenes[-1]["at"] == 100.0
    world.now = 100.25
    await world.look()
    assert world.child.kept == [100.25] and len(world.child.scenes) == 1
    # One that does not take it is started again.
    world.child.keeps, world.now = False, 100.5
    assert await world.look()
    assert world.child.starts == 2 and world.child.scenes[-1]["at"] == 100.5
    # With nothing in sight there is nothing to say.
    world.screen = replace(SCREEN, prompt=True)
    await world.look()
    await world.look()
    assert len(world.child.kept) == 2


@pytest.mark.asyncio
async def test_what_the_process_has_and_what_is_in_sight_are_told_apart(world, caplog) -> None:
    """The gateway stalled between the reading and the scene, so the process keeps it hidden."""
    world.child.seen = False
    with caplog.at_level("WARNING"):
        answer = await world.draw(LINE)
    assert (answer["drawn"], answer["on_screen"]) == (1, 0)
    assert answer["hidden"].startswith(drawing.WHY_LATE)
    # It has the scene, so that is not sent again; the next look says that it shows.
    world.child.seen = True
    with caplog.at_level("WARNING"):
        await world.look()
    assert len(world.child.scenes) == 1 == world.child.starts
    assert "desktop agent drawing: 1 items in sight again" in caplog.messages
    again = await world.draw(LINE)
    assert again["on_screen"] == 2 and "hidden" not in again


@pytest.mark.asyncio
async def test_a_mark_whose_time_ran_out_meanwhile_is_not_counted(world) -> None:
    world.child.showing = lambda: setattr(world, "now", world.now + 1.0)
    await world.draw(LINE, seconds=60)
    answer = await world.draw(LINE, seconds=1)
    assert (answer["on_screen"], "hidden" in answer) == (1, False)


@pytest.mark.asyncio
async def test_an_id_of_an_earlier_gateway_clears_nothing(world) -> None:
    before, now = (drawing.Drawings(child=_Child(), read=world.read) for _ in range(2))  # type: ignore[arg-type]
    ids = []
    for drawings in (before, now):
        answer = await drawings.draw(
            drawing.read_request({"items": [LINE]}),
            session_key=DESK,
            call=drawings.begin(),
            why_off=lambda: "",
            refusal=lambda: None,
        )
        ids += answer["ids"]
    assert ids[0] != ids[1] and all(len(name) <= 20 for name in ids)
    assert await now.clear(DESK, frozenset({ids[0]})) == 0
    assert await now.clear(DESK, frozenset({ids[1]})) == 1


@pytest.mark.asyncio
async def test_no_end_is_remembered_once_no_call_can_ask_for_it(world) -> None:
    import gc

    call = world.drawings.begin()
    for n in range(50):
        await world.drawings.clear(f"dashboard:{n}")
    assert len(call.ended) == 50
    del call
    gc.collect()
    assert not world.drawings._begun and not hasattr(world.drawings, "_ended")


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["closed", "time", "display"])
async def test_a_draw_brings_nothing_back_that_ended_in_another_chat(world, editor, why) -> None:
    """Before the watch looks again: the draw's own reading tells of the end."""
    closed: list[str] = []
    other = {"why_off": lambda: "its chat is closed" * bool(closed), "key": "dashboard:a"}
    if why == "display":
        await world.draw(LINE, display=2, **other)
    else:
        await world.draw(LINE, seconds=5, **other)
    world.screen = replace(SCREEN, prompt=True)
    await world.look()
    world.screen = SCREEN
    if why == "closed":
        closed.append("yes")
    elif why == "time":
        world.now += 5
    else:
        world.screen = replace(SCREEN, displays=(MAIN,), ids=(1,))
    await world.draw(TEXT)
    assert world.on == ["2.1"] and [s.id for s in world.drawings.shown] == ["2.1"]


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
async def test_an_end_with_no_loop_is_quiet(world, monkeypatch) -> None:
    world.drawings.end("Stop")  # no call ever began
    await world.draw(LINE)
    gone = asyncio.new_event_loop()
    gone.close()
    world.drawings._loop = gone
    world.drawings.end("Stop")
    monkeypatch.delattr(drawing, "made")  # the first import is under way
    desktop_agent.end_drawings("Stop")
    assert world.on == ["1.1"]


@pytest.mark.asyncio
async def test_an_end_of_a_while_ago_leaves_what_was_asked_for_since(world) -> None:
    await world.draw(LINE)
    before = world.drawings.begin()
    world.now += 10
    since = world.drawings.begin()
    await world.draw(LINE, call=since)
    world.now += 5
    world.drawings.end("Stop", ago=8)
    await world.settle()
    assert world.on == ["2.1"]
    # So does a call under way: the one from before draws nothing any more.
    with pytest.raises(drawing.DrawRefused):
        await world.draw(LINE, call=before)
    await world.draw(LINE, call=since)
    assert world.on == ["2.1", "3.1"]


@pytest.mark.asyncio
async def test_a_mark_follows_its_window_and_waits_while_that_is_away(world, editor) -> None:
    await world.draw(RING, {**TEXT, "element": 3, "points": []}, LINE, app="Editor")
    places = {item["id"]: item for item in world.child.scenes[-1]["items"]}

    def moved(dx: float, dy: float) -> None:
        for item in world.child.scenes[-1]["items"]:
            was = places[item["id"]]
            x, y = was["strokes"][0][0]
            assert item["strokes"][0][0] == pytest.approx([x + dx, y + dy], abs=0.11)
            for (_t, a), (_u, b) in zip(was["lines"], item["lines"]):
                assert b == pytest.approx([a[0] + dx, a[1] + dy, a[2], a[3]])

    at = replace(EDITOR, bounds=(260.0, 130.0, 600.0, 400.0))
    world.screen = replace(SCREEN, windows=(at, OTHER))
    await world.look()
    assert world.on == ["1.1", "1.2", "1.3"] and not any(
        item["fresh"] for item in world.child.scenes[-1]["items"]
    )
    moved(60.0, 30.0)
    # Closed, minimized or on another desktop: it is not in the list of what is on the screen.
    # So is a window with its number and another owner, and one whose place cannot be read.
    for windows in ((OTHER,), (replace(at, pid=9),), (replace(at, bounds=ds.EVERYWHERE),)):
        world.screen = replace(SCREEN, windows=windows)
        await world.look()
        assert world.on == [] and len(world.drawings.shown) == 3
    # Covered at the button alone, and then nowhere: it is back where the window is now.
    over = ds.WindowAt(13, 503, (735.0, 448.0, 8.0, 8.0))
    world.screen = replace(SCREEN, windows=(over, EDITOR))
    await world.look()
    assert world.on == ["1.3"]
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1", "1.2", "1.3"]
    moved(0.0, 0.0)


@pytest.mark.asyncio
async def test_a_mark_goes_to_the_display_its_window_goes_to(world, editor) -> None:
    await world.draw(RING, app="Editor")
    world.screen = replace(SCREEN, windows=(replace(EDITOR, bounds=(1600.0, 100.0, 600.0, 400.0)),))
    await world.look()
    assert {item["display"] for item in world.child.scenes[-1]["items"]} == {1}
    # Off every display, it is nowhere.
    world.screen = replace(SCREEN, windows=(replace(EDITOR, bounds=(9000.0, 100.0, 600.0, 400.0)),))
    await world.look()
    assert world.on == [] and world.drawings.shown


@pytest.mark.asyncio
async def test_a_mark_is_not_shown_beside_a_window_that_became_too_small_for_it(
    world, editor
) -> None:
    await world.draw(RING, app="Editor")
    world.screen = replace(SCREEN, windows=(replace(EDITOR, bounds=(200.0, 100.0, 300.0, 200.0)),))
    await world.look()
    assert world.on == [] and world.drawings.shown


@pytest.mark.asyncio
async def test_a_line_whose_window_no_longer_reaches_it_waits(world, editor) -> None:
    """From the lower left to the upper right: the rectangle around it still touches the window."""
    await world.draw({"kind": "line", "points": [[0.05, 0.95], [0.95, 0.05]]}, app="Editor")
    small = replace(EDITOR, bounds=(200.0, 100.0, 200.0, 130.0))
    assert di.overlap(world.drawings.shown[0].mark.rect, small.bounds)
    world.screen = replace(SCREEN, windows=(small,))
    await world.look()
    assert world.on == [] and world.drawings.shown
    # A part of it in the window is enough.
    world.screen = replace(SCREEN, windows=(replace(EDITOR, bounds=(200.0, 100.0, 400.0, 300.0)),))
    await world.look()
    assert world.on == ["1.1"]


@pytest.mark.asyncio
async def test_an_arrow_waits_while_its_tip_is_outside_its_window(world, editor) -> None:
    arrow = {"kind": "arrow", "points": [[0.1, 0.5], [1.0, 0.5]]}
    assert (await world.draw(arrow, app="Editor"))["on_screen"] == 1
    narrow = replace(EDITOR, bounds=(200.0, 100.0, 400.0, 400.0))
    world.screen = replace(SCREEN, windows=(narrow, OTHER))
    await world.look()
    assert world.on == [] and world.drawings.shown
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("edge", ["left", "right", "top", "foot"])
async def test_an_arrow_at_an_element_flush_with_the_edge_of_its_window_shows(
    world, editor, edge
) -> None:
    """The tip is a little outside the element, so here outside the window: the element counts."""
    await world.draw({"kind": "arrow", "element": 3, "points": [[0.1, 0.1]]}, app="Editor")
    (x, y, wide, high), (left, top, width, height) = (
        world.drawings.shown[0].mark.near[0],
        EDITOR.bounds,
    )
    cut = {
        "left": (x, top, left + width - x, height),
        "right": (left, top, x + wide - left, height),
        "top": (left, y, width, top + height - y),
        "foot": (left, top, width, y + high - top),
    }[edge]
    window = replace(EDITOR, bounds=cut)
    shown = replace(world.drawings.shown[0], window=window)
    there = drawing._there(shown, replace(SCREEN, windows=(window, OTHER)))
    assert not isinstance(there, str), there
    # An arrow at an element that lies outside the window is hidden.
    away = replace(window, bounds=(x + wide + 20.0, top, 200.0, height))
    shown = replace(world.drawings.shown[0], window=away)
    screen = replace(SCREEN, windows=(away, OTHER))
    assert drawing._there(shown, screen) == drawing.WHY_OUTSIDE


@pytest.mark.asyncio
async def test_a_text_is_shown_whole_or_not_at_all(world, editor) -> None:
    """Its ghost and its start are on the display, and its end would be past the right edge."""
    await world.draw({**TEXT, "points": [[0.5, 0.5]]}, app="Editor")
    at = replace(EDITOR, bounds=(1000.0, 100.0, 600.0, 400.0))
    world.screen = replace(SCREEN, displays=(MAIN,), ids=(1,), windows=(at,))
    await world.look()
    assert world.on == [] and world.drawings.shown
    world.screen = SCREEN
    await world.look()
    assert world.on == ["1.1"]
    # So does one on a display that became too small for it.
    await world.draw({**TEXT, "in": "display"}, app="Editor")
    world.screen = replace(SCREEN, displays=((0.0, 0.0, 200.0, 900.0), SIDE))
    await world.look()
    assert "2.1" not in world.on and len(world.drawings.shown) == 2


@pytest.mark.asyncio
async def test_a_text_whose_ghost_would_leave_the_display_waits(world, editor) -> None:
    await world.draw({**TEXT, "points": [[0.05, 0.5]]}, app="Editor")
    world.screen = replace(SCREEN, windows=(replace(EDITOR, bounds=(-60.0, 100.0, 600.0, 400.0)),))
    await world.look()
    assert world.on == [] and world.drawings.shown


@pytest.mark.asyncio
async def test_a_changed_display_takes_its_marks_along_and_a_lost_one_ends_them(world) -> None:
    await world.draw(LINE, TEXT)
    await world.draw(LINE, display=2)
    # The main display has fewer points now, and the other one stands under it.
    main, side = (0.0, 0.0, 720.0, 450.0), (0.0, 450.0, 1000.0, 800.0)
    world.screen = replace(SCREEN, displays=(main, side))
    await world.look()
    items = {item["id"]: item for item in world.child.scenes[-1]["items"]}
    assert items["1.1"]["strokes"][0][0] == [72.0, 45.0]
    assert items["2.1"]["strokes"][0][0] == [100.0, 530.0]
    _text, (x, y, wide, high) = items["1.2"]["lines"][0]
    assert 0 < x and x + wide < 720 and 0 < y and y + high < 450
    world.screen = replace(SCREEN, displays=(MAIN,), ids=(1,))
    await world.look()
    assert world.on == ["1.1", "1.2"] and len(world.drawings.shown) == 2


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
    # Both are on the window of their element.
    assert shown.window == ring.window == EDITOR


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


# ── the ghost ──


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [LINE, TEXT], ids=["line", "text"])
async def test_no_display_item_is_there_without_its_ghost(world, item) -> None:
    await world.draw(item)
    ghost = world.child.scenes[-1]["items"][0]["strokes"][0]
    left, top = min(x for x, _y in ghost), min(y for _x, y in ghost)
    over = ds.WindowAt(13, 503, (left, top, 14.0, 24.0))
    # An ordinary window is under the drawing, and an inspector is over it.
    world.screen = replace(SCREEN, windows=(over, EDITOR))
    await world.look()
    assert world.on == ["1.1"] and len(world.child.scenes) == 1
    world.screen = replace(SCREEN, windows=(replace(over, layer=3), EDITOR))
    await world.look()
    # A line gets its ghost elsewhere; a text carries its own, and waits.
    assert world.on == (["1.1"] if item is LINE else [])
    if item is LINE:
        assert world.child.scenes[-1]["items"][0]["strokes"][0] != ghost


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
async def test_a_ghost_that_is_covered_stands_on_the_other_side(world, editor) -> None:
    await world.draw(RING, app="Editor")
    assert world.last == ["g1.1", "1.1"]

    def ghost() -> di.Mark:
        (ring,), _hidden = world.drawings._judged(world.screen)
        assert ring.sign is not None
        return ring.sign

    x, y, _wide, _high = ghost().rect
    over = ds.WindowAt(13, 503, (x, y, 10.0, 10.0))
    world.screen = replace(SCREEN, windows=(over, EDITOR))
    await world.look()
    assert world.last == ["g1.1", "1.1"] and not di.covers(over.bounds, ghost())


@pytest.mark.asyncio
async def test_a_stroke_with_no_place_for_its_ghost_is_refused(world, editor) -> None:
    await world.draw(RING, app="Editor")
    x, y, wide, high = world.drawings.shown[0].mark.rect
    await world.drawings.clear(DESK)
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
    assert world.on == []
    answer = await world.draw(item, app="Editor")
    assert answer["refused"] == [{"item": 1, "why": ds.WHY_COVERED}]


@pytest.mark.asyncio
async def test_a_stroke_that_can_not_be_signed_is_not_kept(world, editor) -> None:
    await world.draw({**TEXT, "in": "display"}, app="Editor", seconds=60)
    wide = {"kind": "line", "points": [[0.05, 0.5], [0.95, 0.5]]}
    # Windows over all of the editor but a slit for the line.
    slit = [
        ds.WindowAt(21, 503, (0.0, 0.0, 1440.0, 292.0)),
        ds.WindowAt(22, 503, (0.0, 308.0, 1440.0, 500.0)),
    ]
    world.screen = replace(SCREEN, windows=(*slit, EDITOR))
    answer = await world.draw(wide, app="Editor", seconds=1)
    assert (answer["drawn"], answer["on_screen"], answer["ids"]) == (0, 1, [])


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
    assert world.on == []
