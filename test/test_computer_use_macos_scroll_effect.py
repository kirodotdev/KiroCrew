"""What a macOS scroll read back, as the one Effect line words it.

``MacOSBackend.scroll`` has five ok routes, and each reports exactly the evidence it
has: the scroll bar's own position when the page-area route read it, nothing when the
accessibility action or the wheel event ran, since neither reads anything back. So:

* the bar's position moved toward the requested end: ``confirmed``; moved the other
  way: ``could not confirm`` (the value cannot be read back), after one press;
* the bar already sits at the requested end, so nothing is pressed: ``no change
  seen``, an ok result, never ``Error:``;
* the bar reports no position, before the press or after it: ``could not confirm``
  (the value cannot be read back);
* the refused accessibility action moved the bar itself before the presses (a real
  AXScrollArea reset its view to the top): ``could not confirm`` (the value cannot be
  read back), since the presses started from where the refusal left it;
* the accessibility scroll action was accepted: ``could not confirm`` (no readback),
  and a page refused after an accepted one ends the scroll there, since a bar read
  after the accepted pages cannot say what the call did;
* the wheel event was posted: ``could not confirm`` (no readback).

The driver's own text says what was sent and never what the Effect line says, so no
claim is made twice. The disabled-bar and the no-frame refusals carry no fact. All of
it runs through the fake frameworks on every host.
"""

from __future__ import annotations

import pytest
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _req,
    _stage_scroll_bar,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _Fakes

from kiro_crew.computer_use import (
    effect,
    macos_driver,
    macos_ffi,
    scroll_bar_macos,
    served_call,
    snapshot_macos,
)
from kiro_crew.computer_use.index import SnapshotIndex
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    DriverResult,
    EffectFact,
    ElementRec,
)

# The ``fakes`` fixture replaces ctypes.CDLL and find_library, so the shared macOS
# handle caches are put back after each test (see the helpers module).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_REFUSED = ("AXScrollDownByPage", "AXScrollUpByPage")

#: Words that would say in the driver's text what the Effect line says: every value
#: and reason, plus the stems of a sentence pointing at the tree or the bar's position.
_ECHOES = (
    *effect.VALUES,
    *effect.REASONS,
    "confirm",
    "no change",
    "nothing moved",
    "refreshed",
    "read back",
    "no position",
)


def _scroll_area(fakes: _Fakes, *, refused: bool) -> ElementRec:
    """A framed scroll area with no scroll bar; *refused* refuses its AX scroll action."""
    window = _stage_window(
        fakes,
        children=[{"role": "AXScrollArea", "frame": (100.0, 200.0, 400.0, 300.0)}],
        bounds=(50.0, 60.0, 800.0, 600.0),
    )
    if refused:
        area = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
        for action in _REFUSED:
            fakes.ax.perform_results[(area, action)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
    return next(
        r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.role == "AXScrollArea"
    )


def _route(name: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> ElementRec:
    """Stage the window for route *name* and return the record to scroll down."""
    if name == "accessibility action":
        return _scroll_area(fakes, refused=False)
    if name == "wheel event":
        return _scroll_area(fakes, refused=True)
    if name == "scroll bar moved":
        return _stage_scroll_bar(fakes, monkeypatch, position=0.0)[0]
    if name == "scroll bar at the end":
        return _stage_scroll_bar(fakes, monkeypatch, position=1.0)[0]
    if name == "scroll bar unreadable before":
        return _stage_scroll_bar(fakes, monkeypatch, position=0.0, unreadable_from=0)[0]
    assert name == "scroll bar unreadable after"
    return _stage_scroll_bar(fakes, monkeypatch, position=0.0, unreadable_from=1)[0]


_UNREAD = (effect.COULD_NOT_CONFIRM, effect.REASON_UNREADABLE)
_NOTHING_READ = (effect.COULD_NOT_CONFIRM, effect.REASON_NO_READBACK)
#: Each route, the fact it must report, and the value and reason that fact words.
_ROUTES = {
    "scroll bar moved": (EffectFact(READBACK_MATCHED, True), (effect.CONFIRMED, "")),
    "scroll bar at the end": (EffectFact(READBACK_UNCHANGED, True), (effect.NO_CHANGE_SEEN, "")),
    "scroll bar unreadable before": (EffectFact(READBACK_INCONCLUSIVE, True), _UNREAD),
    "scroll bar unreadable after": (EffectFact(READBACK_INCONCLUSIVE, True), _UNREAD),
    "accessibility action": (None, _NOTHING_READ),
    "wheel event": (None, _NOTHING_READ),
}


def _scroll(name: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> DriverResult:
    return macos_driver.MacOSBackend().scroll(_APP, _route(name, fakes, monkeypatch), "down", 1.0)


@pytest.mark.parametrize("name", sorted(_ROUTES))
def test_each_route_reports_the_fact_its_evidence_allows(
    name: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    fact, worded = _ROUTES[name]
    result = _scroll(name, fakes, monkeypatch)
    assert result.ok is True, result.text
    assert result.effect == fact
    assert effect.resolve(result.effect) == worded


@pytest.mark.parametrize("name", sorted(_ROUTES))
def test_no_route_text_says_what_the_effect_line_says(
    name: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    folded = _scroll(name, fakes, monkeypatch).text.casefold()
    assert [echo for echo in _ECHOES if echo.casefold() in folded] == []


@pytest.mark.parametrize("name", sorted(_ROUTES))
def test_the_service_ends_each_route_with_its_one_effect_line(
    name: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """The model's text: the driver's line, then exactly one Effect line."""
    fact, _ = _ROUTES[name]
    service = ComputerUseService(backend=macos_driver.MacOSBackend(), idx=SnapshotIndex())
    text = service.scroll(_APP, _route(name, fakes, monkeypatch), "down", 1.0)
    detail, last = text.split("\n")
    assert last == effect.line(fact)
    assert not detail.startswith(ERROR_PREFIX)
    assert effect.EFFECT_PREFIX not in detail


def test_the_bar_at_its_end_is_named_and_nothing_is_pressed(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=1.0)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 3.0)
    assert result.text == f"element {rec.index} is already at the bottom"
    assert not presses
    assert not [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]


def test_an_unreadable_bar_still_counts_its_press(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch):
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.0, unreadable_from=0)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 2.0)
    assert (
        result.text == f"pressed the down page area of element {rec.index}'s scroll bar 1 time(s)"
    )
    assert len(presses) == 1
    assert not [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]


def test_a_scroll_ended_between_two_pages_tells_how_many_it_made(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.0)
    there = served_call.ServedCall(refusal=lambda: "they are typing there" if presses else None)
    with served_call.serving(there):
        result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 3.0)
    assert (result.ok, len(presses)) == (True, 1), result.text
    assert "down 1 of 3 page(s)" in result.text


def test_a_page_refused_after_an_accepted_one_ends_on_the_accessibility_route(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """The accepted page took the bar to its end, so a bar read after it shows no
    change the call did not make: the result keeps the action's default line, and
    no page area is pressed and no wheel event posted for the pages already sent."""
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.4, ax_pages=1)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 3.0)
    assert result.ok is True
    assert result.text == f"scrolled element {rec.index} down 1 of 3 page(s)"
    assert result.effect is None
    assert not presses
    assert not [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]


def test_a_bar_that_moves_the_other_way_is_not_confirmed(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """A scroll down that left the bar higher did not do what was asked, whatever it did,
    so the move is not confirmed and no more pages are pressed the same way."""
    real_page_area = scroll_bar_macos.page_area

    def swapped(bar: object, direction: str) -> object:
        return real_page_area(bar, "up" if direction == "down" else "down")

    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.7)
    monkeypatch.setattr(scroll_bar_macos, "page_area", swapped)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 3.0)
    assert result.ok is True
    assert result.effect == EffectFact(READBACK_INCONCLUSIVE, True)
    assert effect.resolve(result.effect) == _UNREAD
    assert len(presses) == 1
    assert result.text == (
        f"pressed the down page area of element {rec.index}'s scroll bar 1 time(s), and "
        "its scroll position went the other way (70% -> 10%)"
    )
    folded = result.text.casefold()
    assert [echo for echo in _ECHOES if echo.casefold() in folded] == []


def test_a_bar_unread_before_the_press_and_read_after_it_is_inconclusive(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """With no position before, there is no direction to compare, so nothing is. The
    first two reads are the one before the accessibility action and the one before
    the press."""
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.0)
    real_position = scroll_bar_macos.position_of
    reads: list[object] = []

    def first_unread(bar: object) -> "float | None":
        reads.append(bar)
        return None if len(reads) <= 2 else real_position(bar)

    monkeypatch.setattr(scroll_bar_macos, "position_of", first_unread)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 2.0)
    assert result.ok is True, result.text
    assert result.effect == EffectFact(READBACK_INCONCLUSIVE, True)
    assert len(presses) == 2


def test_a_refused_action_that_moved_the_bar_is_not_confirmed(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """The refusal took the bar from 60% to the top and the press took it back to 60%,
    so the view did not move, and a fact read from the refusal's position on would
    confirm a page this call never scrolled."""
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.6, refusal_moves_to=0.0)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 1.0)
    assert result.ok is True, result.text
    assert result.effect == EffectFact(READBACK_INCONCLUSIVE, True)
    assert effect.resolve(result.effect) == _UNREAD
    assert len(presses) == 1
    assert result.text == (
        f"pressed the down page area of element {rec.index}'s scroll bar 1 time(s) after "
        "the refused accessibility action had changed its scroll position (60% before "
        "that action, 0% after it, 60% after the presses)"
    )
    folded = result.text.casefold()
    assert [echo for echo in _ECHOES if echo.casefold() in folded] == []


def test_a_refused_action_that_moved_the_bar_to_its_end_is_not_called_already_there(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
):
    """The bar reads its end only because the refusal put it there, so the call did
    change the view: no ``no change seen``, and the route falls through as for any
    press that moves nothing."""
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.5, refusal_moves_to=1.0)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 1.0)
    assert result.ok is True, result.text
    assert result.effect is None
    assert "wheel scroll" in result.text
    assert [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]
    assert len(presses) == 1


def test_the_disabled_bar_refusal_carries_no_fact(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch):
    rec, presses = _stage_scroll_bar(fakes, monkeypatch, position=0.0, enabled=False)
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 1.0)
    assert result.ok is False
    assert "already fits" in result.text
    assert result.effect is None
    assert not presses


def test_the_no_frame_refusal_carries_no_fact(fakes: _Fakes):
    window = _stage_window(fakes, children=[{"role": "AXScrollArea"}])
    area = fakes.heap.payload(fakes.ax.attrs[(window, "AXChildren")])[0]
    for action in _REFUSED:
        fakes.ax.perform_results[(area, action)] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
    rec = next(
        r for r in snapshot_macos.build_snapshot(_APP, _req()).elements if r.role == "AXScrollArea"
    )
    result = macos_driver.MacOSBackend().scroll(_APP, rec, "down", 1.0)
    assert result.ok is False
    assert "pagedown" in result.text
    assert result.effect is None
    assert not [a for (n, a) in fakes.cg.calls if n == "CGEventPostToPid"]
