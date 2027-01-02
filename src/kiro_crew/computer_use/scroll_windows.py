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
index) and the pages sent (and the ``pages`` asked for, when that was not a whole
number). The read after the pages goes through the scroller they went to, and a scroll
position is the scroller's own state, so it is the scroll's Effect fact: a position
that moved toward the requested end is ``READBACK_MATCHED``, one that stayed is
``READBACK_UNCHANGED`` (the text says when that is the requested end), and one that
moved the other way or cannot be read is ``READBACK_INCONCLUSIVE``. The text gives
the positions and never the verdict, which the Effect line words. A scroller whose
live ``IsEnabled`` is False is refused before the first page, with nothing sent, and a
first page it answers with "disabled" gets the text that says that page was sent
(:mod:`disabled_windows`); both name the scroller as the result does, so a container
that reads disabled is the one named, not the element inside it. A page that gets no
answer before the client's timeout
(``UIA_E_TIMEOUT``) may have scrolled, so it ends the scroll ok with the timed-out
Effect and the count of pages sent, that one included; a read inside a later page that
times out ends it the same way without counting that page, and so does the position
read after the last page. Before the first page, a read's timeout (the position, the
enabled state or one inside the page) leaves as ``windows_ffi.UiaTimedOut``, the
not-responding refusal, because nothing was sent. Nothing here moves the pointer, sends
a keystroke or writes focus, and nothing brings an element into view: that moves the
view to an element rather than by pages, a different gesture than the one asked for.

A browser scrolls once it has answered, and counts the next page from where it was then.
So after each page the position is read until it is another one (``effect.reread_late``),
and the next page goes out then, unless that is the requested end or the person has pressed
Stop. A browser gets there in one step, also on a page that asks for a smooth scroll, so
that is where it rests. In a scroll that starts at the requested end, and once a page moved
nothing, no page is waited for. The window answers all the while, so :mod:`stuck_windows` is
told after each page, and a long scroll keeps no other call out of it.

Called from inside the driver's guarded block, so a native fault here is a refusal.
"""

from __future__ import annotations

from typing import Sequence

from kiro_crew.computer_use import disabled_windows, effect, stuck_windows, windows_ffi
from kiro_crew.computer_use.snapshot_windows import ChainElement
from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
    AppRef,
    DriverResult,
    EffectFact,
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
#: What the position read after the pages says, for ``effect`` to word. It goes through
#: the element the pages were sent to, and the position is that scroller's own state.
_MOVED = EffectFact(readback=READBACK_MATCHED, same_handle=True)
_STAYED = EffectFact(readback=READBACK_UNCHANGED, same_handle=True)
_UNREAD = EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)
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
    naming the scroller as *what* does. A page that times out ends the scroll ok with the
    timed-out Effect (see the module docstring).
    """
    horizontal, vertical = amounts
    sideways = horizontal != windows_ffi.ScrollAmount_NoAmount
    whole_pages = max(1, int(abs(pages)))
    end = _ENDS[direction][1]
    at: "float | None" = before
    moves = before != end

    def where() -> "float | None":
        """The position now, ``None`` when it cannot be read."""
        read = windows_ffi.scroll_percent(link.element, horizontal=sideways)
        if read is None or read[0] != windows_ffi.S_OK:
            return None
        return None if read[1] == windows_ffi.UIA_ScrollPatternNoScroll else read[1]

    def arrived() -> "float | None":
        """The position, read until the scroller has left *at* while it *moves*."""
        return effect.reread_late(where, lambda now: not moves or now != at)

    done = 0
    why = ""
    timed_out = False
    for _ in range(whole_pages):
        try:
            if done and moves:
                # A browser scrolls after it said yes, and counts a page from where it was
                # then, so one that is sent before the last has arrived is lost.
                now = arrived()
                moves = now not in (None, at, end)
                at = now
                if now == end:
                    break
            hr = windows_ffi.scroll_element(link.element, horizontal=horizontal, vertical=vertical)
        except windows_ffi.UiaTimedOut:
            # A read inside this page got no answer, so this page was not sent. Before
            # the first page nothing was, and the not-responding refusal says so.
            if done == 0:
                raise
            timed_out = True
            break
        if hr == windows_ffi.UIA_E_TIMEOUT:
            # Sent, and it may have scrolled before the app stopped answering.
            done += 1
            timed_out = True
            break
        if hr != windows_ffi.S_OK:
            if done == 0 and hr is not None:
                disabled = disabled_windows.refusal(app, rec, _ACTION, hr, target=what)
                if disabled is not None:
                    return disabled
            why = "it no longer offers scrolling" if hr is None else f"0x{hr & 0xFFFFFFFF:08X}"
            moves = False  # the pages before it have arrived
            break
        done += 1
        # The wait that follows is no sign of a window that has stopped answering.
        stuck_windows.answered(app.window_id)
    if done == 0:
        return DriverResult(
            ok=False,
            text=_ERR_FIRST_PAGE.format(
                what=what, app=app.bundle_id or app.name, direction=direction, why=why
            ),
        )
    count = f"{done}" if done == whole_pages else f"{done} of {whole_pages}"
    sent = f"{count} page(s)"
    if pages != whole_pages:
        sent += f" for pages={pages:g}"
    after = None
    if not timed_out:
        try:
            after = arrived()
        except windows_ffi.UiaTimedOut:
            # The pages were sent; only the reading after them got no answer.
            timed_out = True
    failed = f". Page {done + 1} failed ({why}), so the rest were not sent" if why else ""
    if timed_out:
        return DriverResult(
            ok=True,
            text=(
                f"sent {sent} {direction} to {what}, then {app.bundle_id or app.name} "
                f"stopped answering{failed}"
            ),
            app=app,
            effect=effect.TIMED_OUT,
        )
    position = f"{_noun(sideways)} position"
    if after is None:
        fact = _UNREAD
        text = (
            f"scrolled {what} {direction} {sent}; its {position} was {_percent(before)} "
            "and could not be read afterwards"
        )
    elif (after - before) * (_ENDS[direction][1] - before) > 0:
        fact = _MOVED
        text = (
            f"scrolled {what} {direction} {sent}: {position} {_percent(before)} -> "
            f"{_percent(after)}"
        )
    elif after != before:
        fact = _UNREAD
        text = (
            f"sent {sent} {direction} to {what}, and its {position} went the other way: "
            f"{_percent(before)} -> {_percent(after)}"
        )
    elif after == _ENDS[direction][1]:
        fact = _STAYED
        text = (
            f"sent {sent} {direction} to {what}, which is at the {_ENDS[direction][0]} "
            f"({position} {_percent(after)})"
        )
    else:
        fact = _STAYED
        text = f"sent {sent} {direction} to {what} ({position} {_percent(after)} before and after)"
    return DriverResult(ok=True, text=text + failed, app=app, effect=fact)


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
