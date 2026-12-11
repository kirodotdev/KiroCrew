"""Windows scroll through the nearest scroller: which element moves, and what it did.

``computer_scroll`` names an element, and on Windows the element a model reads is often
not the one that scrolls: a file in Explorer is a ``ListItem`` inside the ``List`` that
scrolls, and a line of text in Settings sits inside a scroll viewer. So the scroller is:

* **the addressed element itself**, when its cached ``IsScrollPatternAvailable`` is True
  and the requested axis scrolls there (its ``ScrollPercent`` on that axis is not
  ``UIA_ScrollPatternNoScroll``);
* **otherwise its nearest container that scrolls on that axis**, read from the lookup's
  own walk (``snapshot_windows.addressed_chain``), so a container's index is the one the
  model was shown. The choice is per axis: a scroll down passes a nearer container that
  scrolls only sideways.

Only a definite cached True makes a candidate, as for ``ElementRec.actions``, so a
container that cannot scroll costs no live call. A candidate's position read is both the
axis check and the reading before the scroll. Three answers end the search early:

* a candidate whose position read FAILS refuses, the pattern fetch included, and no
  container further out is tried. Scrolling one would move a view the caller did not
  reach, as the press ladder never falls onward from a failed rung;
* a secure scroller refuses rather than being passed over, for the reason the dispatch
  chokepoint refuses a scroll aimed at a secure field: scrolling it can show what it
  masks. The verdict is the one the lookup read live;
* a candidate whose cached flag is True but which answers live that it has no pattern
  is passed over, because nothing was attempted on it.

Then one ``LargeIncrement`` or ``LargeDecrement`` per whole unit of ``pages`` (at least
one) through ``windows_ffi.scroll_element`` (the one ``Scroll`` call site), stopping at
the first page that does not answer ``S_OK``, and the position is read again. That is a
page in the provider's own terms, what Page Down or a click in the scroll bar's track
moves, so how far it goes is the provider's choice: the result reports the
``ScrollPercent`` before and after, and the model reads the distance from those. It
names what scrolled (``element N``, or the role of an unnamed wrapper that has no
index), the pages sent (and the ``pages`` asked for, when that was not a whole number),
and says when nothing moved. A scroller whose live ``IsEnabled`` is False is refused
before the first page, with nothing sent, and a first page it answers with "disabled"
gets the text that says that page was sent (:mod:`disabled_windows`); both name the
scroller as the result does, so a container that reads disabled is the one named, not
the element inside it. Nothing here moves the pointer, sends a keystroke or writes
focus, and nothing brings an element into view: that moves the view to an element
rather than by pages, a different gesture than the one asked for.

Called from inside the driver's guarded block, so a native fault here is a refusal.
"""

from __future__ import annotations

from typing import Sequence

from kiro_crew.computer_use import disabled_windows, windows_ffi
from kiro_crew.computer_use.snapshot_windows import ChainElement
from kiro_crew.computer_use.types import (
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
    AppRef,
    DriverResult,
    ElementRec,
)

#: The end each direction scrolls toward, and the position ``ScrollPercent`` reads there.
_ENDS: "dict[str, tuple[str, float]]" = {
    SCROLL_UP: ("top", 0.0),
    SCROLL_DOWN: ("bottom", 100.0),
    SCROLL_LEFT: ("left edge", 0.0),
    SCROLL_RIGHT: ("right edge", 100.0),
}

_ERR_READ_FAILED = (
    "could not read the {axis} scroll position of {what} in {app} (0x{hr:08X}), so it was "
    "not scrolled, and no container further out was scrolled in its place"
)
_ERR_SECURE = (
    "refusing to scroll {what} in {app}: it is a secure ({role}) field, and scrolling it "
    "could show what it masks"
)
_ERR_FIRST_PAGE = "could not scroll {what} in {app} {direction}: the first page failed ({why})"
#: What the disabled refusal names as the refused call.
_ACTION = "Scroll"


def scroll(
    app: AppRef,
    rec: ElementRec,
    chain: "Sequence[ChainElement]",
    direction: str,
    amounts: "tuple[int, int]",
    pages: float,
) -> "DriverResult | None":
    """Scroll the nearest scroller on *chain* toward *direction*, a page per unit of *pages*.

    *rec* is the addressed element's record, and *chain* is
    ``snapshot_windows.addressed_chain``'s for it, non-empty and starting at that
    element. *amounts* is the ``(horizontal, vertical)`` ``ScrollAmount`` pair for
    *direction*, with ``NoAmount`` on the idle axis. *pages* is the count the caller
    asked for; one page is sent per whole unit of it, and at least one. ``None`` when
    neither the element nor any container scrolls on that axis, so the driver names
    that refusal.
    """
    horizontal = amounts[0]
    sideways = horizontal != windows_ffi.ScrollAmount_NoAmount
    name = app.bundle_id or app.name
    for link in chain:
        cached = windows_ffi.cached_prop(
            link.element, windows_ffi.UIA_IsScrollPatternAvailablePropertyId
        )
        if cached is not True:
            continue
        read = windows_ffi.scroll_percent(link.element, horizontal=sideways)
        if read is None:
            continue
        hr, before = read
        what = _subject(link, chain[0], sideways)
        if hr != windows_ffi.S_OK:
            return DriverResult(
                ok=False,
                text=_ERR_READ_FAILED.format(
                    axis=_noun(sideways), what=what, app=name, hr=hr & 0xFFFFFFFF
                ),
            )
        if before == windows_ffi.UIA_ScrollPatternNoScroll:
            continue
        if link.secure:
            return DriverResult(
                ok=False, text=_ERR_SECURE.format(what=what, app=name, role=link.role)
            )
        disabled = disabled_windows.before(app, rec, link.element, _ACTION, target=what)
        if disabled is not None:
            return disabled
        return _scroll_pages(app, rec, link, what, direction, amounts, pages, before)
    return None


def _scroll_pages(
    app: AppRef,
    rec: ElementRec,
    link: ChainElement,
    what: str,
    direction: str,
    amounts: "tuple[int, int]",
    pages: float,
    before: float,
) -> DriverResult:
    """Send one page per whole unit of *pages* to the scroller, then report what moved.

    A first page answered with "disabled" refuses in the words that say it was sent,
    naming the scroller as *what* does.
    """
    horizontal, vertical = amounts
    sideways = horizontal != windows_ffi.ScrollAmount_NoAmount
    whole_pages = max(1, int(abs(pages)))
    done = 0
    why = ""
    for _ in range(whole_pages):
        hr = windows_ffi.scroll_element(link.element, horizontal=horizontal, vertical=vertical)
        if hr != windows_ffi.S_OK:
            if done == 0 and hr is not None:
                disabled = disabled_windows.refusal(app, rec, _ACTION, hr, target=what)
                if disabled is not None:
                    return disabled
            why = "it no longer offers scrolling" if hr is None else f"0x{hr & 0xFFFFFFFF:08X}"
            break
        done += 1
    if done == 0:
        return DriverResult(
            ok=False,
            text=_ERR_FIRST_PAGE.format(
                what=what, app=app.bundle_id or app.name, direction=direction, why=why
            ),
        )
    read = windows_ffi.scroll_percent(link.element, horizontal=sideways)
    after = None
    if read is not None and read[0] == windows_ffi.S_OK:
        if read[1] != windows_ffi.UIA_ScrollPatternNoScroll:
            after = read[1]
    count = f"{done}" if done == whole_pages else f"{done} of {whole_pages}"
    sent = f"{count} page(s)"
    if pages != whole_pages:
        sent += f" for pages={pages:g}"
    position = f"{_noun(sideways)} position"
    if after is None:
        text = (
            f"scrolled {what} {direction} {sent}, but its {position} could not be read "
            f"afterwards (it was {_percent(before)}), so compare the refreshed tree to see "
            "whether the view moved"
        )
    elif after != before:
        text = (
            f"scrolled {what} {direction} {sent}: {position} {_percent(before)} -> "
            f"{_percent(after)}"
        )
    elif after == _ENDS[direction][1]:
        text = (
            f"{what} is already at the {_ENDS[direction][0]}, so nothing moved "
            f"({position} {_percent(after)})"
        )
    else:
        text = (
            f"{what} accepted the scroll {direction} of {sent} but nothing moved "
            f"({position} stayed at {_percent(after)})"
        )
    if why:
        text += f". Page {done + 1} failed ({why}), so the rest were not sent"
    return DriverResult(ok=True, text=text, app=app)


def _subject(link: ChainElement, addressed: ChainElement, sideways: bool) -> str:
    """How a result names the scroller *link*: by index, and how it relates to the target.

    The addressed element is always indexed, and so is every container but a structural
    wrapper, which has no name either, so its role is what names it.
    """
    if link is addressed:
        return f"element {link.index}"
    relation = (
        f"the nearest container of element {addressed.index} that scrolls "
        f"{'horizontally' if sideways else 'vertically'}"
    )
    if link.index is None:
        return f"an unnamed {link.role} with no index ({relation})"
    return f"element {link.index} ({link.role}, {relation})"


def _noun(sideways: bool) -> str:
    return "horizontal" if sideways else "vertical"


def _percent(value: float) -> str:
    """A ``ScrollPercent`` reading as the result prints it: one decimal at most."""
    return f"{round(value, 1):g}%"


__all__ = ["scroll"]
