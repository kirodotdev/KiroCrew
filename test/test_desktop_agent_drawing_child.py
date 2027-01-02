"""The process the desktop agent's drawings are on, and its supervisor, on fakes.

``computer_use.annotation_proc`` runs its real window and layer code against the recording
ObjC runtime of the overlay tests, so the selectors that keep a drawing harmless (clicks go
through, no capture shows it, no fill, never in front) are assertions.
``computer_use.annotation`` runs its real lifecycle against a fake process: a stop ends it
whatever it does, and a child that does not answer is ended.
"""

from __future__ import annotations

import asyncio
import io
import json
import math

import pytest
from test_computer_use_overlay import _FakeRuntime

from kiro_crew.computer_use import annotation as annotation_mod
from kiro_crew.computer_use import annotation_proc as proc
from kiro_crew.computer_use import overlay, overlay_proc
from kiro_crew.computer_use.types import OVERLAY_READY_LINE
from kiro_crew.testing.wait import async_wait_until, default_timeout

DISPLAYS = [[0, 0, 1440, 900], [1440, -200, 1000, 800]]


def _item(name="1.1", **changes):
    item = {
        "id": name,
        "display": 0,
        "strokes": [[[10, 20], [110, 20]]],
        "lines": [],
        "color": "red",
        "width": 4.5,
        "size": 0,
        "until": 65.0,
        "fresh": True,
    }
    return {**item, **changes}


def _scene(*items, displays=DISPLAYS, at=1e9):
    return {"type": "scene", "displays": displays, "items": list(items), "at": at}


def _looked(windows, clock) -> None:
    """The gateway's word that the screen was read just now."""
    windows.apply({"type": "keep", "at": clock.now})
    windows.tick()


class _Runtime(_FakeRuntime):
    """The overlay's fake, with a handle of its own for each layer and open paths."""

    reduce_motion = False

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.made = 0
        self.styled = 0
        self.strings: dict[int, bytes] = {}
        self.opened: list[tuple] = []

    def msg(self, receiver, selector, restype, argtypes, *args):
        super().msg(receiver, selector, restype, argtypes, *args)
        assert len(argtypes) == len(args), selector
        self.sends[-1] = (selector, args)
        if selector == "accessibilityDisplayShouldReduceMotion":
            return self.reduce_motion
        if selector == "backingScaleFactor":
            return 2.0
        if restype is None:
            return None
        if selector == "initWithString:attributes:":
            self.styled = len(self.strings[args[0]].decode())
        if selector == "size":
            return overlay_proc.CGSize(self.styled * 10.04, 30.0)
        self.made += 1
        if selector == "stringWithUTF8String:":
            self.strings[0x100000 + self.made] = args[0]
        return 0x100000 + self.made

    def open_path(self, points):
        self.opened.append(tuple(points))
        return 0x900000 + len(self.opened)

    def media_time(self) -> float:
        return 1000.0


class _Clock:
    now = 50.0

    def __call__(self) -> float:
        return self.now


def _windows(**kw):
    runtime, clock = _Runtime(**kw), _Clock()
    windows = proc.DrawingWindows(runtime, clock)
    assert windows.start()
    return windows, runtime, clock


# ── the window ──


def test_a_window_lets_every_click_through_and_is_in_no_capture() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item()))
    assert runtime.args_for("setIgnoresMouseEvents:") == [(True,), (True,)]
    assert runtime.args_for("setSharingType:") == [(0,), (0,)]
    assert runtime.args_for("setOpaque:") == [(False,), (False,)]
    # Over application windows, and under the panel (3) and every alert and menu.
    assert runtime.args_for("setLevel:") == [(2,), (2,)]
    behavior = runtime.args_for("setCollectionBehavior:")[0][0]
    assert behavior & 1 and behavior & 256
    assert runtime.args_for("setActivationPolicy:") == [(1,)]


def test_it_never_comes_to_the_front_or_reads_input() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item(), _item("1.2", lines=[["Hi", [10, 10, 90, 30]]], size=18)))
    windows.tick()
    sent = set(runtime.selectors())
    assert "orderFrontRegardless" in sent
    for selector in sent:
        for word in ("makeKey", "makeMain", "activateIgnoring", "nextEvent", "Monitor", "cursor"):
            assert word not in selector


def test_no_shape_is_ever_filled() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item(), _item("1.2", color="yellow")))
    fills = runtime.args_for("setFillColor:")
    assert len(fills) == 4 and set(fills) == {(None,)}


def test_only_the_display_with_an_item_shows_its_window() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item(display=1, strokes=[[[1450, -190], [1500, -100]]])))
    assert runtime.selectors().count("orderFrontRegardless") == 1
    frames = [args[0] for args in runtime.args_for("initWithContentRect:styleMask:backing:defer:")]
    # AppKit counts from the main display's bottom left corner.
    assert [(f.origin.x, f.origin.y) for f in frames] == [(0.0, 0.0), (1440.0, 300.0)]
    # Points are local to the display's window, from its bottom.
    assert runtime.opened[0] == ((10.0, 790.0), (60.0, 700.0))


# ── scenes ──


def test_a_scene_keeps_what_it_still_names_and_drops_the_rest() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item("a"), _item("b")))
    opened = len(runtime.opened)
    windows.apply(_scene(_item("b"), _item("c")))
    assert windows.count == 2 and len(runtime.opened) == opened + 2  # c alone: edge and ink
    assert runtime.selectors().count("removeFromSuperlayer") == 2
    assert runtime.selectors().count("release") == 2
    windows.apply(_scene())
    assert windows.count == 0 and "orderOut:" in runtime.selectors()


def test_each_item_goes_at_its_own_end() -> None:
    """Nobody tells this process, so also when the gateway is busy."""
    windows, runtime, clock = _windows()
    windows.apply(_scene(_item("a", until=52.0), _item("b", until=350.0)))
    clock.now = 51.9
    _looked(windows, clock)
    assert windows.count == 2 and "orderOut:" not in runtime.selectors()
    clock.now = 52.0
    _looked(windows, clock)
    assert list(windows._shown) == ["b"] and "orderOut:" not in runtime.selectors()
    clock.now = 350.0
    windows.tick()
    assert windows.count == 0 and "orderOut:" in runtime.selectors()


def test_it_is_out_of_sight_while_nobody_looks_and_comes_back() -> None:
    """The gateway stalls, and a password field can have the focus by now."""
    windows, runtime, clock = _windows()

    def shown() -> int:
        sent = runtime.selectors()
        return sent.count("orderFrontRegardless") - sent.count("orderOut:")

    windows.apply(_scene(_item("a", until=350.0), at=50.0))
    clock.now = 52.0
    windows.tick()
    assert shown() == 1
    clock.now = 52.1
    windows.tick()
    windows.measure({"texts": [["ab", 18]]})
    assert shown() == 0 and windows.count == 1
    # An old reading that comes late, and one that is none, show nothing.
    clock.now = 60.0
    for at in (57.0, None, "x", math.nan):
        windows.apply({"type": "keep", "at": at})
        assert shown() == 0
    drawn = runtime.selectors().count("addAnimation:forKey:")
    windows.apply({"type": "keep", "at": 59.9})
    assert shown() == 1 and windows.count == 1
    assert runtime.selectors().count("addAnimation:forKey:") == drawn
    # A scene on an old reading is kept, and waits as well.
    windows.apply(_scene(_item("a", until=350.0), _item("b", until=350.0), at=50.0))
    assert shown() == 0 and windows.count == 2


@pytest.mark.parametrize("then", ["nothing", "another", "moved"])
def test_after_a_stall_nothing_old_is_shown_before_the_first_new_look(then) -> None:
    """The rule: what comes into sight again is what the newest reading allows, and no other, not
    for a moment. A password field can have the focus by then."""
    windows, runtime, clock = _windows()
    windows.apply(_scene(_item("a", until=None), at=50.0))
    clock.now = 60.0
    windows.tick()
    assert runtime.selectors()[-1] == "orderOut:"
    seen: list[dict] = []
    show = windows._show

    def showing(window, on) -> None:
        show(window, on)
        if window.visible:
            seen.append({name: shown.item for name, shown in windows._shown.items()})

    windows._show = showing
    new = {
        "nothing": [],
        "another": [_item("b", until=None)],
        "moved": [_item("a", until=None, strokes=[[[30, 20], [130, 20]]])],
    }[then]
    for command in ({"type": "other"}, {"type": "keep", "at": 57.0}):
        windows.apply(command)
    windows.measure({"texts": [["ab", 18]]})
    windows.tick()
    assert seen == []
    windows.apply(_scene(*new, at=59.9))
    allowed = {item.id: item for item in proc.read_scene(_scene(*new))[1]}
    assert all(one == allowed for one in seen) and bool(seen) is bool(new)
    assert windows.in_sight


def test_a_new_process_shows_nothing_before_a_reading_allows_it() -> None:
    windows, runtime, clock = _windows()
    windows.tick()
    windows.apply(_scene(_item("a"), at=clock.now - 5))
    assert windows.count == 1 and not windows.in_sight
    assert "orderFrontRegardless" not in runtime.selectors()


def test_a_scene_sets_the_end_of_what_is_there_anew() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item("a", until=52.0)))
    opened = len(runtime.opened)
    windows.apply(_scene(_item("a", until=60.0, fresh=False)))
    assert windows._shown["a"].item.until == 60.0 and len(runtime.opened) == opened


def test_what_moved_or_comes_back_is_there_at_once() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item("a")))
    drawn = runtime.selectors().count("addAnimation:forKey:")
    assert drawn
    windows.apply(_scene(_item("a", strokes=[[[20, 20], [120, 20]]], fresh=False)))
    assert windows.count == 1 and runtime.opened[-1] == ((20.0, 880.0), (120.0, 880.0))
    windows.apply(_scene())
    windows.apply(_scene(_item("a", fresh=False)))
    assert windows.count == 1 and runtime.selectors().count("addAnimation:forKey:") == drawn
    assert set(runtime.args_for("setDisableActions:")) == {(True,)}


@pytest.mark.parametrize("until", [None, 1e308])
def test_an_item_with_no_end_stays(until) -> None:
    windows, _runtime, clock = _windows()
    windows.apply(_scene(_item("a", until=until)))
    clock.now = 1e9
    windows.tick()
    assert windows.count == 1


def test_changed_displays_get_new_windows() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item("a")))
    windows.apply(_scene(_item("a"), displays=[[0, 0, 800, 600]]))
    assert runtime.selectors().count("close") == 2 and windows.count == 1


def test_a_fault_while_drawing_takes_everything_down() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item("a")))
    runtime._fail_on = {"setStrokeColor:"}
    windows.apply(_scene(_item("a"), _item("b")))
    assert windows.count == 0 and runtime.selectors()[-1] == "drain"


def test_new_items_are_drawn_one_after_another_unless_motion_is_reduced() -> None:
    windows, runtime, _clock = _windows()
    text = _item("b", lines=[["Hi", [10, 10, 90, 30]]], size=18, color="white")
    windows.apply(_scene(_item("a"), text))
    begins = [args[0] for args in runtime.args_for("setBeginTime:")]
    assert begins == sorted(begins) and begins[0] == 1000.0 and begins[-1] > 1000.2
    keys = runtime.args_for("addAnimation:forKey:")
    assert len(keys) == 5  # edge and ink of two strokes, and the text's reveal

    still, quiet, _clock = _windows()
    quiet.reduce_motion = True
    still.apply(_scene(_item("a"), text))
    assert still.count == 2 and "addAnimation:forKey:" not in quiet.selectors()


def test_a_text_is_a_plain_string_with_room_for_its_last_letter() -> None:
    windows, runtime, _clock = _windows()
    windows.apply(_scene(_item(lines=[["<b>hé 你</b>", [10, 10, 90, 30]]], size=18)))
    texts = [args[0] for args in runtime.args_for("stringWithUTF8String:")]
    assert "<b>hé 你</b>".encode() in texts
    frames = [args[0] for args in runtime.args_for("setFrame:")]
    holder, *layers = frames
    # A text layer cuts what does not fit it, and the holder cuts nothing.
    assert all(f.origin.x + f.size.width >= holder.size.width + 18 for f in layers)
    assert all(f.origin.y < 0 and f.origin.y + f.size.height == 30 for f in layers)
    assert runtime.args_for("setMasksToBounds:") == [(True,), (True,)]  # the two windows
    assert not any("HTML" in s or "Markdown" in s for s in runtime.selectors())


def test_a_text_is_measured_as_it_is_drawn() -> None:
    windows, runtime, _clock = _windows()
    asked = {"type": "measure", "texts": [["ab你", 28], ["", 18.0]]}
    assert windows.measure(asked) == [[0.0, 10.0, 20.1, 30.1], [0.0]]
    fonts = [args[1] for args in runtime.args_for("fontWithName:size:")]
    assert fonts == [28.0] * 3 and runtime.selectors()[-1] == "drain"
    assert windows.count == 0


@pytest.mark.parametrize(
    "texts", ["x", [["ok", 18], ["a\x00", 18]], [["ok", 18], [3, 18]], [["ok", 18], ["a", "b"]]]
)
def test_a_question_that_is_not_well_formed_gets_a_short_answer(texts) -> None:
    windows, _runtime, _clock = _windows()
    assert len(windows.measure({"texts": texts})) == (1 if isinstance(texts, list) else 0)


def test_a_fault_while_measuring_gets_a_short_answer() -> None:
    windows, runtime, _clock = _windows()
    runtime._fail_on = {"size"}
    assert windows.measure({"texts": [["ab", 18]]}) == []


def test_a_schedule_is_in_order_and_short_however_much_there_is() -> None:
    _displays, items = proc.read_scene(_scene(*[_item(str(i)) for i in range(60)]))
    rows = proc.schedule(items, 50.0)
    flat = [part for row in rows for part in row]
    assert all(a[0] + a[1] <= b[0] + 1e-6 for a, b in zip(flat, flat[1:]))
    assert flat[-1][0] + flat[-1][1] <= proc.SCENE_SECS + 1e-6
    assert proc.schedule((), 50.0) == []
    # A short life shows it all too: the last stroke is done halfway.
    last = proc.schedule(items[:24], 64.0)[-1][-1]
    assert last[0] + last[1] <= 0.5 + 1e-6


BAD = [
    ("not an item",),
    (_item(id=""),),
    (_item(id="x" * 41),),
    (_item(id=3),),
    (_item(display=2),),
    (_item(display=True),),
    (_item(display=-1),),
    (_item(color="pink"),),
    (_item(color=["red"]),),
    (_item(width="4"),),
    (_item(width=math.nan),),
    ({k: v for k, v in _item().items() if k != "until"},),
    (_item(until=math.inf),),
    (_item(until="9"),),
    (_item(strokes=[]),),
    (_item(strokes="x"),),
    (_item(strokes=[[[0, 0]]]),),
    (_item(strokes=[[[0, 0], [math.nan, 1]]]),),
    (_item(strokes=[[[0, 0], [10**400, 1]]]),),
    (_item(strokes=[[[0, 0], [1]]]),),
    (_item(strokes=[[[0, 0], [True, 1]]]),),
    (_item(strokes=[[[0, 0]] * 1001]),),
    (_item(strokes=[[[0, 0], [1, 1]]] * 7),),
    (_item(lines=[["a", [0, 0, 5, 5]]] * 4),),
    (_item(lines=[["a", [0, 0, 0, 5]]]),),
    (_item(lines=[["a", [0, 0, 5]]]),),
    (_item(lines=[["a\x00b", [0, 0, 5, 5]]]),),
    (_item(lines=[["a" * 201, [0, 0, 5, 5]]]),),
    (_item(lines=[[5, [0, 0, 5, 5]]]),),
    (_item(lines="x"),),
]


@pytest.mark.parametrize("bad", BAD)
def test_an_item_that_is_not_well_formed_is_dropped_and_the_others_drawn(bad) -> None:
    _displays, items = proc.read_scene(_scene(*bad, _item("good")))
    assert [item.id for item in items] == ["good"]


def test_a_repeated_name_counts_once() -> None:
    _displays, items = proc.read_scene(_scene(_item("a"), _item("a"), _item("b")))
    assert [i.id for i in items] == ["a", "b"]
    _displays, many = proc.read_scene(_scene(*[_item(str(i)) for i in range(500)]))
    assert len(many) == proc.MAX_ITEMS


@pytest.mark.parametrize(
    "displays", [None, [], [[0, 0, 0, 5]], [[0, 0, 5]], [[0, 0, 9, 9]] * 17, [3]]
)
def test_displays_that_cannot_be_read_draw_nothing(displays) -> None:
    windows, _runtime, _clock = _windows()
    windows.apply(_scene(_item("a")))
    windows.apply(_scene(_item("b"), displays=displays))
    assert windows.count == 0


# ── the process ──


def _serve(monkeypatch, text, windows=None):
    out = io.StringIO()
    monkeypatch.setattr(proc.sys, "stdin", io.StringIO(text))
    monkeypatch.setattr(proc.sys, "stdout", out)
    windows = windows or _windows()[0]
    windows.pump = lambda _seconds: None
    assert proc.serve(windows) == 0
    return out.getvalue().split("\n"), windows


def test_the_process_answers_each_command_and_ends_with_its_input(monkeypatch) -> None:
    lines = [
        _scene(_item("a"), _item("b", color="pink")),
        {"type": "keep", "at": 50.0},
        {"type": "other"},
    ]
    lines.append({"type": "measure", "texts": [["ab", 18]]})
    text = "not json\n[1]\n" + "".join(json.dumps(line) + "\n" for line in lines)
    said, windows = _serve(monkeypatch, text)
    assert said == [
        f"{OVERLAY_READY_LINE} 1 1",
        *["KIROCREW_DRAWN 1 1"] * 3,
        "KIROCREW_MEASURED [[0.0,10.0,20.1]]",
        "",
    ]
    assert windows.count == 0 and windows._windows == []


def test_an_item_whose_time_runs_out_as_it_is_made_was_taken(monkeypatch) -> None:
    """Else the gateway would take a sound process for a broken one, and start it again."""
    windows = _windows()[0]
    scene = _scene(_item("a", until=50.0), _item("b", until=None), at=50.0)
    said, _windows_ = _serve(monkeypatch, json.dumps(scene) + "\n", windows)
    assert said[1] == "KIROCREW_DRAWN 2 1"
    windows.apply(scene)
    assert list(windows._shown) == ["b"]


def test_a_line_too_long_ends_it(monkeypatch) -> None:
    scene = json.dumps(_scene(_item("a"))) + "\n"
    monkeypatch.setattr(proc, "MAX_LINE_BYTES", 5000)
    said, windows = _serve(monkeypatch, scene + " " * 6000 + "\n" + scene)
    assert len(said) == 3 and windows.count == 0


def test_an_app_that_cannot_start_reports_not_ready(monkeypatch) -> None:
    windows = proc.DrawingWindows(_Runtime(fail_on={"sharedApplication"}))
    assert not windows.start()
    said, _windows_ = _serve(monkeypatch, "", windows)
    assert said[0] == f"{OVERLAY_READY_LINE} 0"


def test_off_macos_the_module_ends_at_once(monkeypatch) -> None:
    monkeypatch.setattr(proc.platform_compat, "IS_MACOS", False)
    assert proc.main() == 0
    monkeypatch.setattr(proc.platform_compat, "IS_MACOS", True)

    def no_appkit():
        raise OSError("none")

    monkeypatch.setattr(proc, "DrawingRuntime", no_appkit)
    assert proc.main() == 0
    monkeypatch.setattr(proc, "DrawingRuntime", _Runtime)
    monkeypatch.setattr(proc, "serve", lambda windows: 7)
    assert proc.main() == 7


def test_the_run_loop_pump_is_the_cursors(monkeypatch) -> None:
    windows, runtime, _clock = _windows()
    windows.pump(0.01)
    assert "runMode:beforeDate:" in runtime.selectors()
    assert overlay_proc.CursorOverlayWindow.pump


# ── the supervisor ──


class _Pipe:
    def __init__(self, process) -> None:
        self.process, self.closed = process, False

    def write(self, data: bytes) -> None:
        command = json.loads(data)
        self.process.commands.append(command)
        if self.process.answers is not None:
            self.process.said.put_nowait(self.process.answers(command))

    async def drain(self) -> None:
        pass

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True
        self.process.end()


class _Out:
    def __init__(self, process) -> None:
        self.process = process

    async def readline(self) -> bytes:
        return await self.process.said.get()


def _count(command) -> bytes:
    return f"KIROCREW_DRAWN {len(command.get('items', []))} 1\n".encode()


class _Process:
    pid = 4242

    def __init__(self, answers=_count) -> None:
        self.answers = answers
        self.commands: list[dict] = []
        self.said: asyncio.Queue = asyncio.Queue()
        self.said.put_nowait(f"{OVERLAY_READY_LINE} 1 1\n".encode())
        self.returncode = None
        self.stdin, self.stdout = _Pipe(self), _Out(self)

    def end(self) -> None:
        if self.returncode is None:
            self.returncode = 0
            self.said.put_nowait(b"")

    async def wait(self) -> int:
        while self.returncode is None:
            await asyncio.sleep(0)
        return self.returncode


@pytest.fixture
def spawned(monkeypatch):
    made: list[_Process] = []
    killed: list[int] = []
    made_with: dict = {"answers": _count}

    async def spawn(*argv, **kw):
        assert argv[-1] == "kiro_crew.computer_use.annotation_proc"
        made.append(_Process(made_with["answers"]))
        return made[-1]

    async def kill(pid, _signal):
        killed.append(pid)
        made[-1].end()

    monkeypatch.setattr(overlay.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(overlay.platform_compat, "kill_process_tree_async", kill)
    monkeypatch.setattr(annotation_mod, "ANSWER_SECS", 0.02)  # flake-ok: a child that never answers
    yield made, killed, made_with
    overlay.set_drawing_child(None)


SCENE = {"displays": DISPLAYS, "items": [_item("a"), _item("b")]}


@pytest.mark.asyncio
async def test_a_child_is_started_once_and_stop_ends_it(spawned) -> None:
    made, killed, _with = spawned
    child = annotation_mod.DrawingChild()
    await child.stop()
    assert await child.show(SCENE) is None and made == []
    assert await child.start() and not await child.start()
    assert len(made) == 1 and child.running
    assert await child.show(SCENE) == (2, True)
    assert await child.show({**SCENE, "items": []}) == (0, True)
    assert await child.keep(7.5) and made[0].commands[-1] == {"type": "keep", "at": 7.5}
    assert overlay.drawing_pid() == 4242
    await child.stop()
    # The end of its input ends it, so it is not killed.
    assert overlay.drawing_pid() == 0 and not child.running and killed == []
    # One that ended by itself is noticed, and the next start makes another.
    await child.start()
    made[1].end()
    assert await child.show(SCENE) is None
    assert await child.start() and len(made) == 3 and await child.show(SCENE) == (2, True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answers",
    [
        None,
        lambda c: b"",
        lambda c: b"KIROCREW_DRAWN x 1\n",
        lambda c: b"KIROCREW_DRAWN 2 x\n",
        lambda c: b"hello there\n",
    ],
)
async def test_a_child_that_does_not_answer_is_ended_and_the_next_start_tries_again(
    spawned, answers
) -> None:
    made, _killed, made_with = spawned
    made_with["answers"] = answers
    child = annotation_mod.DrawingChild()
    for _ in range(4):
        assert await child.start()
        assert await child.show(SCENE) is None
        assert overlay.drawing_pid() == 0
    assert len(made) == 4 and all(one.returncode == 0 for one in made)
    made_with["answers"] = _count
    await child.start()
    assert await child.show(SCENE) == (2, True)


@pytest.mark.asyncio
async def test_an_answer_that_came_while_the_loop_stalled_counts(spawned, monkeypatch) -> None:
    made, _killed, made_with = spawned
    made_with["answers"] = None
    child = annotation_mod.DrawingChild()
    await child.start()
    loop = asyncio.get_running_loop()
    now = [loop.time()]
    monkeypatch.setattr(loop, "time", lambda: now[0])  # it moves only here
    # Longer than a step of any clock: the loop takes a shorter wait for over at once.
    monkeypatch.setattr(annotation_mod, "ANSWER_SECS", default_timeout())
    going = asyncio.ensure_future(child.show(SCENE))
    for _ in range(5):
        await asyncio.sleep(0)
    assert made[0].commands and not going.done()
    # It takes a few steps of the loop to get here, as the pipe's own line does.
    loop.call_soon(loop.call_soon, loop.call_soon, made[0].said.put_nowait, _count(SCENE))
    now[0] += annotation_mod.ANSWER_SECS + 1  # the loop stalls for longer than the child has
    assert await going == (2, True) and child.running


@pytest.mark.asyncio
async def test_a_child_that_ignores_the_end_of_its_input_is_killed(spawned, monkeypatch) -> None:
    made, killed, _with = spawned
    monkeypatch.setattr(overlay, "OVERLAY_STOP_TIMEOUT_SECS", 0.01)  # flake-ok: it never exits
    child = annotation_mod.DrawingChild()
    await child.start()
    made[0].stdin.close = lambda: None
    assert await child.stop()
    assert killed == [4242] and not child.running and overlay.drawing_pid() == 0


@pytest.mark.asyncio
async def test_a_child_that_does_not_exit_is_kept_and_none_starts_beside_it(
    spawned, monkeypatch
) -> None:
    made, _killed, _with = spawned
    monkeypatch.setattr(overlay, "OVERLAY_STOP_TIMEOUT_SECS", 0.01)  # flake-ok: it never exits
    child = annotation_mod.DrawingChild()
    await child.start()
    end, made[0].end = made[0].end, lambda: None
    assert not await child.stop() and child.stuck and overlay.drawing_pid() == 4242
    assert await child.start() and len(made) == 1
    assert await child.show(SCENE) is None and await child.keep(1.0) is None
    assert made[0].commands == []
    end()
    assert not child.stuck and await child.stop()
    assert await child.start() and len(made) == 2 and await child.show(SCENE) == (2, True)


@pytest.mark.asyncio
async def test_a_second_stop_waits_for_the_end_the_first_one_asked_for(
    spawned, monkeypatch
) -> None:
    made, killed, _with = spawned
    monkeypatch.setattr(overlay, "OVERLAY_STOP_TIMEOUT_SECS", default_timeout())
    child = annotation_mod.DrawingChild()
    await child.start()
    end, made[0].end = made[0].end, lambda: None
    stops = [asyncio.ensure_future(child.stop()) for _ in range(2)]
    for _ in range(5):
        await asyncio.sleep(0)
    assert not any(stop.done() for stop in stops) and overlay.drawing_pid() == 4242
    end()
    assert await asyncio.gather(*stops) == [True, True]
    assert overlay.drawing_pid() == 0 and killed == []


TEXTS = (("ab", 18.0), ("4", 28.0))


@pytest.mark.asyncio
async def test_the_child_is_asked_how_wide_a_text_is(spawned) -> None:
    made, killed, made_with = spawned
    made_with["answers"] = lambda c: b"KIROCREW_MEASURED [[0,9.5,20],[0,24.6]]\n"
    child = annotation_mod.DrawingChild()
    await child.start()
    assert await child.measure(()) == {} and made[0].commands == []
    assert await child.measure(TEXTS) == {TEXTS[0]: [0, 9.5, 20], TEXTS[1]: [0, 24.6]}
    assert made[0].commands == [{"type": "measure", "texts": [["ab", 18.0], ["4", 28.0]]}]
    assert child.running and killed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        b"KIROCREW_MEASURED [[0,9.5,20]]\n",
        b"KIROCREW_MEASURED [[0,9.5],[0,24.6]]\n",
        b"KIROCREW_MEASURED [[0,9.5,NaN],[0,24.6]]\n",
        b"KIROCREW_MEASURED [[0,9.5,true],[0,24.6]]\n",
        b"KIROCREW_MEASURED nonsense\n",
        b"KIROCREW_MEASURED 3\n",
        b"KIROCREW_DRAWN 2\n",
    ],
)
async def test_a_width_that_is_no_answer_is_no_width(spawned, answer) -> None:
    _made, _killed, made_with = spawned
    made_with["answers"] = lambda c: answer
    child = annotation_mod.DrawingChild()
    await child.start()
    assert await child.measure(TEXTS) is None


@pytest.mark.asyncio
async def test_a_stop_while_an_answer_is_awaited_ends_the_wait(spawned, monkeypatch) -> None:
    made, killed, _with = spawned
    child = annotation_mod.DrawingChild()
    await child.start()
    made[0].answers = None
    monkeypatch.setattr(annotation_mod, "ANSWER_SECS", default_timeout())
    going = asyncio.ensure_future(child.show(SCENE))
    await async_wait_until(lambda: bool(made[0].commands))
    await child.stop()
    assert await going is None
    assert not child.running and killed == [] and len(made) == 1


def test_the_point_guard_does_not_see_the_drawing(monkeypatch) -> None:
    from kiro_crew.computer_use import macos_ffi, point_guard_macos

    rows = [
        macos_ffi.WindowInfo(1, 4242, "Python", "", 2, (0, 0, 1440, 900)),
        macos_ffi.WindowInfo(2, 9, "Editor", "", 0, (0, 0, 800, 600)),
    ]
    monkeypatch.setattr(macos_ffi, "window_list", lambda **_: rows)
    live = type("P", (), {"pid": 4242, "returncode": None})()
    overlay.set_drawing_child(live)
    try:
        assert [w.window_id for w in point_guard_macos.on_screen_windows()] == [2]
        live.returncode = 0
        # The system may give the pid to another program now.
        assert [w.window_id for w in point_guard_macos.on_screen_windows()] == [1, 2]
    finally:
        overlay.set_drawing_child(None)
