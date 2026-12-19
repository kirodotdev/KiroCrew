"""Pin the rendered size of modeled computer-use windows.

Each number is a length of the text ``tools.dispatch_tool`` returns for a modeled
window in ``computer_use_token_fixtures``: one ``computer_get_state`` read, then the
model's one action and the refreshed tree that comes back with it. A change that
moves a number fails here until the same diff updates the row and says why in one
line. Growth is not refused. The pin exists so a claimed saving, or a new cost, is a
number CI checks rather than an estimate in a PR body.

The three part columns say where the refreshed tree's characters go: each is how
much shorter the tree renders once that part is removed from every record. Their
shares of the refresh are printed with any failure.

A screenshot is billed by its area, so the tests at the end pin the pixel budget each
macOS and Windows frame keeps to, and that both drivers encode at its edge.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

import pytest
from computer_use_token_fixtures import WINDOWS, ModeledWindowBackend, WindowModel

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import capture_macos, capture_windows
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import macos_driver, render, screencast
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import snapshot_macos, snapshot_windows
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use import windows_driver
from kiro_crew.computer_use.types import (
    MAX_SCREENSHOT_MAX_PX,
    STATE_FILE_NAME,
    TOOL_GET_STATE,
    AppRef,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

# The service caches each walk under the caller's session; the parts are read back from it.
_SESSION = "dashboard:main"
_WINDOW_ID = "the tree's trailer names the walked window (Window id: N.)"
_PLACEHOLDER = "<one line: why this size changed>"
_CUT = "the cut note names the full node budget and the larger one that shows more"
_UNLISTED = "rows leave out AXShowMenu and AXScrollToVisible"
_NOTE = "the screenshot note is shorter"
_DRAWN = "a frame-only tree ends with the coordinate route; flat depths hide the frame, so indent counts it"


#: Each window's last move: every snapshot ends with its ``Window id: N.`` line, so
#: the model can pass the id back as ``window_id``.
_WINDOW_ID = "every snapshot prints its window id, 16 characters"


class Pin(NamedTuple):
    """One window's sizes, in characters, and why they are what they are."""

    #: The ``computer_get_state`` result, with the screenshot note when one is taken.
    get_state: int
    #: The action's result: the driver's line, then the refreshed tree.
    refresh: int
    #: What the refreshed tree spends on element frames, action lists and indent.
    frames: int
    actions: int
    indent: int
    why: str


# One row per modeled window. Update a row in the diff that moves it, and say why.
PINS: dict[str, Pin] = {
    "mac-textedit": Pin(3067, 2985, 791, 192, 134, _WINDOW_ID),
    "mac-calculator": Pin(1844, 1621, 496, 250, 50, _WINDOW_ID),
    "mac-settings": Pin(8986, 9565, 3454, 380, 1308, _WINDOW_ID),
    "mac-canvas": Pin(1019, 824, 102, 40, 244, _WINDOW_ID),
    "win-notepad": Pin(2199, 2137, 578, 173, 184, _WINDOW_ID),
    "win-calculator": Pin(3117, 2910, 906, 304, 246, _WINDOW_ID),
    "win-settings": Pin(3684, 3465, 1038, 322, 370, _WINDOW_ID),
    "win-canvas": Pin(1057, 871, 104, 43, 256, _WINDOW_ID),
    "web-508-r42": Pin(23318, 23123, 10499, 30, 4378, _WINDOW_ID),
    "web-508-r86": Pin(28742, 28556, 11133, 900, 4888, _WINDOW_ID),
    "web-1200-r42": Pin(54986, 54941, 25282, 30, 10418, _WINDOW_ID),
    "web-1200-r86": Pin(67929, 67893, 26801, 2100, 11630, _WINDOW_ID),
}


def _rendered_without(snap: Snapshot, **blank: object) -> int:
    """How long *snap*'s tree renders with *blank* set on every record."""
    req = snap.walk_budget
    assert req is not None, "the service stamps the budget it walked at"
    stripped = replace(snap, elements=tuple(replace(rec, **blank) for rec in snap.elements))
    return len(render.render_tree(stripped, text_limit=req.text_limit))


def _measure(backend: ModeledWindowBackend, model: WindowModel) -> Pin:
    backend.serve(model)
    app = model.app.name
    shown = cu_tools.dispatch_tool(TOOL_GET_STATE, {"app": app}, session_key=_SESSION)
    acted = cu_tools.dispatch_tool(model.tool, {"app": app, **model.args}, session_key=_SESSION)
    # A refusal would pin the size of an error, not of a window.
    assert not shown.startswith("Error:"), f"{model.name}: {shown[:300]}"
    assert not acted.startswith("Error:"), f"{model.name}: {acted[:300]}"
    assert backend.acted, f"{model.name}: the action never reached the backend"
    # The snapshot the refresh rendered is the one the service cached for it.
    snap = cu_service.get_shared_service().cached(model.app, session_key=_SESSION)
    whole = _rendered_without(snap)
    return Pin(
        get_state=len(shown),
        refresh=len(acted),
        frames=whole - _rendered_without(snap, frame=None),
        actions=whole - _rendered_without(snap, actions=()),
        indent=whole - _rendered_without(snap, depth=0),
        why=_PLACEHOLDER,
    )


@pytest.fixture(name="measure")
def measure_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[WindowModel], Pin]]:
    """Measure models through the real dispatcher, on a scratch data home."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / STATE_FILE_NAME).write_text(json.dumps({"enabled": True}), encoding="utf-8")
    # The pause lets a live UI repaint before the refresh walk; a model has none.
    monkeypatch.setattr(cu_tools, "POST_ACTION_SETTLE_SECS", 0.0)
    # The live view posts each frame to a gateway this test does not run.
    monkeypatch.setattr(screencast, "emit_snapshot_frame", lambda snap: False)
    backend = ModeledWindowBackend()
    cu_backend.register_computer_use_backend(lambda: backend)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    try:
        yield lambda model: _measure(backend, model)
    finally:
        cu_backend.register_computer_use_backend(FakeComputerUseBackend)
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()


def _row(name: str, pin: Pin) -> str:
    numbers = ", ".join(str(n) for n in pin[:5])
    return f'    "{name}": Pin({numbers}, "{pin.why}"),'


def _shares(name: str, pin: Pin) -> str:
    parts = ("frames", "actions", "indent")
    each = ", ".join(f"{part} {getattr(pin, part) / pin.refresh:.0%}" for part in parts)
    return f"    {name}: about {pin.refresh // 4} tokens a refresh at chars/4; {each}"


def test_every_modeled_window_has_one_pin() -> None:
    assert sorted(PINS) == sorted(WINDOWS)


def test_the_rendered_sizes_match_their_pins(measure: Callable[[WindowModel], Pin]) -> None:
    measured = {name: measure(model) for name, model in sorted(WINDOWS.items())}
    moved = {
        name: pin for name, pin in measured.items() if name not in PINS or pin[:5] != PINS[name][:5]
    }
    assert not moved, "\n".join(
        (
            f"the rendered size of {len(moved)} modeled window(s) moved. Paste these rows "
            "into PINS and replace each placeholder with one line saying why:",
            *(_row(name, pin) for name, pin in moved.items()),
            "Where the refreshed tree's characters go now:",
            *(_shares(name, pin) for name, pin in moved.items()),
        )
    )


def test_every_pin_says_why_in_one_line() -> None:
    for name, pin in PINS.items():
        why = pin.why.strip()
        assert why and "\n" not in why and why != _PLACEHOLDER, f"{name}: {pin.why!r}"


_BUDGET = capture_macos.SCREENSHOT_PIXEL_BUDGET


def _frame(bounds: tuple[float, float, float, float], max_px: int) -> tuple[int, int]:
    """The largest frame the encoder can write for *bounds* at the driver's edge.

    Each side is rounded up and given one pixel more, the most the capture and the
    encoder add between them.
    """
    edge = capture_macos.budget_long_edge(bounds, max_px)
    long_side, short_side = max(bounds[2], bounds[3]), min(bounds[2], bounds[3])
    return edge, math.ceil(edge * short_side / long_side) + 1


class TestTheFrameKeepsToThePixelBudget:
    """A frame past about 1.15 megapixels is scaled down before the model reads it.

    It then costs more than the model reads, and the scale the screenshot note prints
    does not match the image, so a point taken off it lands short. A 4:3 window
    encoded at 1280 by 960 (1.23 megapixels), and a square one at 1280 by 1280 (1.64).
    """

    @pytest.mark.parametrize(
        "bounds, max_px, edge",
        [
            ((0, 0, 800, 600), 1280, 1236),
            ((0, 0, 700, 700), 1280, 1071),
            ((0, 0, 800, 600), MAX_SCREENSHOT_MAX_PX, 1236),
            ((0, 0, 600, 800), 1280, 1236),
            ((0, 0, 838, 660), 1280, 1207),
        ],
        ids=["4:3", "square", "4:3-at-the-ceiling", "portrait", "textedit"],
    )
    def test_a_frame_that_would_pass_the_budget_gets_a_shorter_edge(self, bounds, max_px, edge):
        assert capture_macos.budget_long_edge(bounds, max_px) == edge

    @pytest.mark.parametrize(
        "bounds, max_px",
        [
            ((0, 0, 1920, 906), 1280),
            ((0, 0, 3000, 500), MAX_SCREENSHOT_MAX_PX),
            ((0, 0, 320, 152), 1280),
        ],
        ids=["wide", "very-wide-at-the-ceiling", "small"],
    )
    def test_a_frame_inside_the_budget_keeps_the_configured_edge(self, bounds, max_px):
        assert capture_macos.budget_long_edge(bounds, max_px) == max_px

    @pytest.mark.parametrize("bounds", [None, (0, 0, 0, 0), (0, 0, 800, 0)])
    def test_a_window_with_no_size_keeps_the_configured_edge(self, bounds):
        assert capture_macos.budget_long_edge(bounds, 1280) == 1280

    @pytest.mark.parametrize("short_side", [1, 37, 300, 599, 600, 601, 899, 1000])
    @pytest.mark.parametrize("max_px", [1280, MAX_SCREENSHOT_MAX_PX])
    def test_every_shape_stays_inside_and_takes_the_whole_budget(self, short_side, max_px):
        bounds = (0, 0, 1000, short_side)
        width, height = _frame(bounds, max_px)
        assert width * height <= _BUDGET
        if width < max_px:
            # One pixel longer would not fit, so the edge gives nothing away.
            ratio = short_side / 1000
            assert (width + 1) * ((width + 1) * ratio + 2) > _BUDGET

    def test_both_drivers_encode_at_the_budget_edge(self, monkeypatch: pytest.MonkeyPatch):
        app = AppRef(name="Canvas", pid=4190, bundle_id="dev.example.canvas", window_id=402)
        snap = Snapshot(app=app, window_bounds=(10.0, 20.0, 800.0, 600.0))
        asked: list[tuple[str, int]] = []
        for module, platform in ((snapshot_macos, "macos"), (snapshot_windows, "windows")):
            monkeypatch.setattr(module, "build_snapshot", lambda app, req: snap)
        for module, platform in ((capture_macos, "macos"), (capture_windows, "windows")):
            monkeypatch.setattr(
                module,
                "capture_snapshot_image",
                lambda snap, *, max_px, quality, platform=platform: asked.append((platform, max_px))
                or snap,
            )
        req = SnapshotRequest(
            max_nodes=10, max_depth=5, text_limit=100, want_image=True, image_max_px=1280
        )
        assert macos_driver.MacOSBackend().snapshot(app, req).ok
        assert windows_driver.WindowsBackend().snapshot(app, req).ok
        assert asked == [("macos", 1236), ("windows", 1236)]
