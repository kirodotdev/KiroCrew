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
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

import pytest
from computer_use_token_fixtures import WINDOWS, ModeledWindowBackend, WindowModel

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import render, screencast
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.types import STATE_FILE_NAME, TOOL_GET_STATE, Snapshot
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

# The service caches each walk under the caller's session; the parts are read back from it.
_SESSION = "dashboard:main"
_EFFECT_LINE = "the action result gained its one Effect line, about 90 characters"
_PLACEHOLDER = "<one line: why this size changed>"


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
    "mac-textedit": Pin(3488, 3054, 791, 277, 134, _EFFECT_LINE),
    "mac-calculator": Pin(2191, 1617, 496, 262, 50, _EFFECT_LINE),
    "mac-settings": Pin(9393, 9621, 3454, 452, 1308, _EFFECT_LINE),
    "win-notepad": Pin(2542, 2129, 578, 173, 196, _EFFECT_LINE),
    "win-calculator": Pin(3448, 2890, 906, 304, 246, _EFFECT_LINE),
    "win-settings": Pin(4015, 3445, 1038, 322, 370, _EFFECT_LINE),
    "web-508-r42": Pin(23653, 23107, 10499, 30, 4378, _EFFECT_LINE),
    "web-508-r86": Pin(45118, 44581, 11133, 16941, 4888, _EFFECT_LINE),
    "web-1200-r42": Pin(54861, 54816, 25282, 30, 10418, _EFFECT_LINE),
    "web-1200-r86": Pin(105869, 105833, 26801, 40165, 11630, _EFFECT_LINE),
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
