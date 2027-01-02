"""The pause before the window is read again counts from the last event the Mac driver sent.

The driver keeps a window behind for a while after its keys, so most of that pause is over when
the driver returns. An act through accessibility, and the other drivers, note no event: they get
all of it, as before.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _H_ELEMENT,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _dispatch, _enable
from test_computer_use_ffi import _Fakes
from test_computer_use_front_take import _Probe, _probed, _service
from test_computer_use_line_breaks import _Page, _typed
from test_computer_use_macos_lookup_budget import mac_fixture  # noqa: F401

from kiro_crew.computer_use import (
    effect,
    index,
    macos_ffi,
    macos_ffi_ax,
    macos_skylight,
    served_call,
    service,
    set_value_macos,
    snapshot_macos,
    tools,
    type_text_macos,
    what_changed,
)
from kiro_crew.computer_use.service import ActionRefused
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    POST_ACTION_SETTLE_SECS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_TYPE_TEXT,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP

# The fake frameworks replace ctypes.CDLL and find_library, so the shared macOS handle
# caches are put back after each test.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

ALL = POST_ACTION_SETTLE_SECS
LEAST = served_call.BACK_SECS


@pytest.fixture(name="clock")
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    for module in (
        effect,
        index,
        macos_ffi,
        macos_ffi_ax,
        served_call,
        set_value_macos,
        snapshot_macos,
        type_text_macos,
        what_changed,
    ):
        clock.install(monkeypatch, module)
    return clock


@pytest.mark.parametrize(
    "ago, pause, left",
    [
        (None, ALL, ALL),
        (0.0, ALL, ALL),
        (0.06, ALL, ALL - 0.06),
        (0.14, ALL, LEAST),
        (30.0, ALL, LEAST),
        (30.0, 0.01, 0.01),
        (30.0, 0.0, 0.0),
    ],
)
def test_what_is_left_of_the_pause(
    clock: ManualClock, ago: "float | None", pause: float, left: float
) -> None:
    with served_call.serving(served_call.ServedCall()):
        if ago is not None:
            served_call.note_sent()
            clock.advance(ago)
        assert served_call.still_to_wait(pause) == pytest.approx(left)


@pytest.mark.parametrize(
    "tool, how, front, pause",
    [
        (TOOL_PRESS_KEY, {"key": "return"}, False, LEAST),
        (TOOL_TYPE_TEXT, {"text": "Beans"}, False, LEAST),
        (TOOL_PRESS_KEY, {"key": "return"}, True, ALL),
        (TOOL_CLICK, {}, False, ALL),
        (TOOL_SCROLL, {"direction": "down"}, False, ALL),
    ],
    ids=["a key behind", "a text behind", "a key in front", "a press", "a scroll"],
)
def test_the_window_is_read_again_that_long_after_the_last_event(
    mac: _Fakes,
    keystone: Path,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    how: "dict[str, str]",
    front: bool,
    pause: float,
) -> None:
    """A key keeps its window for half a second, and a text that nothing shows for a second more."""

    @contextmanager
    def key_window(_pid: int, _window_id: int) -> "Iterator[bool]":
        yield not front

    _enable(keystone)
    pauses: "list[float]" = []
    waits = SimpleNamespace(
        monotonic=clock.monotonic, sleep=lambda secs: (pauses.append(secs), clock.sleep(secs))
    )
    monkeypatch.setattr(tools, "time", waits)
    monkeypatch.setattr(tools, "POST_ACTION_SETTLE_SECS", ALL)  # flake-ok: the manual clock
    monkeypatch.setattr(service.get_shared_service(), "_wait", clock.sleep)
    monkeypatch.setattr(macos_skylight, "key_window", key_window)
    field, button = mac.new_element(), mac.new_element()
    window = _stage_window(
        mac,
        children=[
            {"handle": field, "role": "AXTextField", "title": "Name"},
            {"handle": button, "role": "AXButton", "title": "Save", "actions": ["AXPress"]},
        ],
    )
    for handle in (field, button):
        mac.ax.attrs[(handle, "AXParent")] = window
    mac.ax.attrs[(field, "AXValue")] = mac.new_string("")
    mac.ax.attrs[(_H_ELEMENT, "AXFocusedUIElement")] = field
    mac.ax.attrs[(_H_ELEMENT, "AXFrontmost")] = mac.new_bool(front)
    shown = _dispatch(TOOL_GET_STATE, app=_APP.name, screenshot=False)
    assert not shown.startswith(ERROR_PREFIX), shown
    cached = index.get_shared_index().get(_APP.window_key, session_key=_SESSION)
    assert cached is not None
    role = "AXButton" if tool == TOOL_CLICK else "AXTextField"
    at = next(rec.index for rec in cached.elements if rec.role == role)
    said = _dispatch(tool, app=_APP.name, element_index=at, **how)
    assert not said.startswith(ERROR_PREFIX), said
    assert pauses == [pytest.approx(pause)]


def test_an_event_counts_from_before_the_wait_that_follows_it(clock: ManualClock) -> None:
    """A click in a window behind waits after its last event, for the app to take it."""
    sent: "list[float]" = []
    with served_call.serving(served_call.ServedCall()):
        macos_ffi._post_built(
            [(True, 1), (False, 2)],  # type: ignore[list-item]
            lambda _down, _event: sent.append(clock.monotonic()),
            presses=bool,
            pause=0.07,
            control="left button",
            gesture="click",
        )
        assert served_call.sent_at() == sent[-1] == sent[0] + 0.07
        assert served_call.still_to_wait(ALL) == pytest.approx(ALL - 0.07)


def test_a_refusal_after_an_event_waits_for_what_is_left_too(clock: ManualClock) -> None:
    waits: "list[float]" = []
    svc = _service(_probed(_Probe(True)), waits)
    with served_call.serving(served_call.ServedCall()):
        served_call.note_sent()
        clock.advance(0.04)
        svc.refused_take(FAKE_FILES_APP, False, ActionRefused("the press failed"))
    assert waits == [pytest.approx(ALL - 0.04)]


def test_lines_written_into_a_page_count_as_its_last_event(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The first line goes by keys, and the page shows what is written after them last."""
    page, clock = _Page(), ManualClock()
    clock.install(monkeypatch, served_call)
    write, wrote = page.write, []

    def writes(*args: object) -> int:
        clock.advance(3)
        wrote.append(clock.monotonic())
        return write(*args)  # type: ignore[arg-type]

    page.write = writes  # type: ignore[method-assign]
    page.install(monkeypatch)
    with served_call.serving(served_call.ServedCall()):
        served_call.note_sent()
        result = _typed(fakes, monkeypatch, "AXTextArea", "x\ny")
        assert result.ok, result.text
        assert [served_call.sent_at()] == wrote
