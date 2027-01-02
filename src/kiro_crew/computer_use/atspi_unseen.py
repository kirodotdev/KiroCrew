"""Parts that may be in view although a walk does not list them.

A walk leaves out what does not say SHOWING. Most of it is out of view. Two kinds of app also say
it of parts that are in view:

- **GTK 3, on a page that is scrolled** (a viewport). It compares a part's place with how far the
  page is scrolled, and counts that place from the nearest window around the part. In an event box,
  a list row or a stack that is not the page's own window, so the answer can be wrong. It is right
  while the page is at its start, and where only plain boxes (fillers) lie between the part and the
  page. A viewport compares itself as well, so the walk goes into every one that is VISIBLE.
- **Chromium and Firefox.** A part answers for its own box alone, and a dialog that stays in its
  place while the page scrolls can lie inside a part that was scrolled away.

:func:`check` has such an app look for itself, in one question (``Collection.GetMatches``): GTK for
the password fields of each page that the walk left a part of out, wherever it is scrolled to, since
it can move while the walk runs; a browser for every part that says SHOWING. On a page at its start,
a list of which the walk read the first rows alone is asked which rows it shows. Every other window
is left alone: LibreOffice builds the cells of a sheet to answer it. Last, and in every window, the
fields that the walk lists are asked what they are by now (:func:`_by_now`): one can start to hide
its text while the walk runs. And a browser can show a page that it does not list
(:func:`_no_page`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from kiro_crew.computer_use import atspi_text, walk_stop
from kiro_crew.computer_use.atspi_tree import (
    COORD_SCREEN,
    COPY_CUT_ACTIONS,
    FIELD_ROLES,
    IFACE_ACCESSIBLE,
    IFACE_ACTION,
    IFACE_APPLICATION,
    IFACE_COMPONENT,
    IFACE_TEXT,
    IFACE_VALUE,
    MANAGED_CHILD_LIMIT,
    ROLE_ALERT,
    ROLE_DIALOG,
    ROLE_DOCUMENT_FRAME,
    ROLE_DOCUMENT_WEB,
    ROLE_FILLER,
    ROLE_FRAME,
    ROLE_PASSWORD_TEXT,
    ROLE_SCROLL_BAR,
    ROLE_UNREADABLE,
    ROLE_VIEWPORT,
    ROOT_PATH,
    SECURE_PASSWORD,
    STATE_DEFUNCT,
    STATE_MANAGES_DESCENDANTS,
    STATE_SHOWING,
    STATE_VISIBLE,
    Ref,
    _call,
    _extents,
    _first_int,
    _first_str,
    _get,
    _one_ref,
    _prop,
    _ref_list,
    _states,
    secure_verdict,
    toolkit_proven,
)
from kiro_crew.computer_use.types import MAX_TREE_DEPTH_LIMIT

if TYPE_CHECKING:
    from kiro_crew.computer_use.atspi_tree import AtspiClient, _Draft, _Scan
    from kiro_crew.dbus_client import Call

IFACE_COLLECTION = "org.a11y.atspi.Collection"
#: The browsers' toolkits, by lowercased name. An app that did not give its name may be one of them.
WEB_TOOLKITS = frozenset({"chromium", "gecko", ""})
#: ``AtspiCollectionMatchType``. Roles are matched with ANY, and none given matches every part. For
#: ALL, bridges up to 2.38 compare the toolkit's own role number, which is another one.
MATCH_ALL = 1
MATCH_ANY = 2
#: A web page.
PAGE_ROLES = frozenset({ROLE_DOCUMENT_WEB, ROLE_DOCUMENT_FRAME})
#: The place for a page in a window of Firefox, and for a frame in a page of both browsers.
ROLE_INTERNAL_FRAME = 28
PAGE_PARTS = PAGE_ROLES | {ROLE_INTERNAL_FRAME}
#: How Chromium lists a dialog of its own, or its search bar, inside its window.
INNER_WINDOW_ROLES = frozenset({ROLE_FRAME, ROLE_DIALOG, ROLE_ALERT})


def _is_browser(toolkit: tuple[str, str]) -> bool:
    return toolkit[0].strip().lower() in WEB_TOOLKITS


def _named(part: Ref, state: int, *roles: int, first: int = 0) -> Call:
    """The question for every part below *part* that is in *state* and has one of *roles*, or for
    the *first* ones among its own children."""
    words = [0, 0, 0]
    for role in roles:
        words[role // 32] |= 1 << role % 32
    signed = [word - (word >> 31 << 32) for word in words]  # the same bits, as an int32
    rule: tuple[object, ...] = ([1 << state, 0], MATCH_ALL, {}, MATCH_ALL)  # states, attributes
    rule += (signed, MATCH_ANY, [], MATCH_ALL, False)  # roles, interfaces, and not the opposite
    args = (rule, 1, first, not first)  # in the tree's order; 0 is all of them, True any depth
    return _call(part, IFACE_COLLECTION, "GetMatches", "(aiia{ss}iaiiasib)uib", args)


def _own(reply: object, window: Ref) -> tuple[set[Ref], bool]:
    """The parts that *reply* names in the app of *window*, and whether it can be read and names no
    others. Nothing is asked of a part of another app."""
    named = _ref_list(reply) or (None,)
    refs = {ref for ref in named if ref is not None and ref.bus == window.bus}
    return refs, refs.issuperset(named)


def _way_up(at: int, drafts: Sequence[_Draft]) -> list[int]:
    """The parts from *at* up to the nearest viewport and what holds it; none outside of one."""
    way = [at]
    while way[-1] >= 0 and drafts[way[-1]].role != ROLE_VIEWPORT:
        way.append(drafts[way[-1]].parent)
    return [*way, drafts[way[-1]].parent] if way[-1] >= 0 else []


def _scrolled(
    client: AtspiClient,
    drafts: Sequence[_Draft],
    left_out: Sequence[_Draft],
    ways: Sequence[list[int]],
    deadline: float,
) -> bool:
    """Whether the page of one of *ways*, or a part on the way up to it, is not at its start.

    It is when the scroll bars beside it, drawn or not, all say zero, and said so in the walk. A
    bar that does not answer and a page without one count as scrolled.
    """
    holders = {at for way in ways for at in way}
    parts = (*drafts, *left_out)
    bars = [part for part in parts if part.role == ROLE_SCROLL_BAR and part.parent in holders]
    calls = [_get(bar.ref, IFACE_VALUE, "CurrentValue") for bar in bars]
    reads = client.batch(calls, deadline=deadline)
    moved = {bar.parent for bar, read in zip(bars, reads) if _prop(read, float) != 0 or bar.value}
    still = {bar.parent for bar in bars} - moved
    return any(way[-1] not in still or not moved.isdisjoint(way) for way in ways)


def _in_left_out(
    client: AtspiClient,
    found: set[Ref],
    listed: set[Ref],
    left_out: Sequence[_Draft],
    deadline: float,
) -> bool:
    """Whether a part that the browser shows, and that has a size, lies inside one left out.

    A part that came after the walk lies in one it lists, and the chosen item of a closed selection
    box in a menu that is not VISIBLE.
    """
    more = list(found - listed)
    calls = [_get(ref, IFACE_ACCESSIBLE, "Parent") for ref in more]
    calls += [_call(ref, IFACE_COMPONENT, "GetExtents", "u", (COORD_SCREEN,)) for ref in more]
    answers = client.batch(calls, deadline=deadline)
    around = {
        ref: _one_ref((_prop(parent, tuple),))
        for ref, parent, place in zip(more, answers, map(_extents, answers[len(more) :]))
        if place is None or min(place[2:]) > 0
    }
    known = listed | around.keys() | {p.ref for p in left_out if STATE_VISIBLE not in p.states}
    return not known.issuperset(around.values())


def _ask(
    client: AtspiClient,
    drafts: Sequence[_Draft],
    left_out: Sequence[_Draft],
    toolkit: tuple[str, str],
    deadline: float,
) -> tuple[set[Ref], str]:
    """What the app names when it looks for itself, and a ``walk_stop`` code.

    ``UNSEEN`` says that parts in view may be missing. ``UNCHECKED`` says that the app did not tell
    all: an answer cannot be read or names no part the walk lists, a part that was left out does
    not give its role, or its password fields are not known to say that they are.
    """
    shown = [part for part in left_out if STATE_VISIBLE in part.states]
    lacking = {part.parent for part in shown if part.role != ROLE_SCROLL_BAR}
    long = {  # lists of which the walk read the first rows alone
        part.at
        for part in drafts
        if STATE_MANAGES_DESCENDANTS in part.states and part.child_count > MANAGED_CHILD_LIMIT
    }
    ways = [way for holder in lacking | long if (way := _way_up(holder, drafts))]
    asked = [
        _named(drafts[pane].ref, STATE_VISIBLE, ROLE_VIEWPORT, ROLE_PASSWORD_TEXT)
        for pane in {way[-1] for way in ways}
    ]
    browser = bool(left_out) and _is_browser(toolkit)
    if browser:
        asked.append(_named(drafts[0].ref, STATE_SHOWING))
    if asked and not toolkit_proven(toolkit):
        return set(), walk_stop.UNCHECKED
    boxed = [way for way in ways if any(drafts[at].role != ROLE_FILLER for at in way[:-2])]
    listed = {part.ref for part in drafts}
    # A row that was read and is out of view says nothing of the next ones: it can lie past the edge
    # of a grid, or a search can hide it. One more than the walk lists is enough to meet a new one.
    rows = [
        _named(drafts[way[0]].ref, STATE_SHOWING, first=len(listed) + 1)
        for way in ways
        if way[0] in long
    ]
    unseen = _scrolled(client, drafts, left_out, boxed, deadline) or any(
        in_view is None or not listed.issuperset(in_view)
        for in_view in map(_ref_list, client.batch(rows, deadline=deadline))
    )
    # What was left out and does not give its role may be a page that the walk did not go into.
    unchecked = any(part.role == ROLE_UNREADABLE for part in shown)
    found: set[Ref] = set()
    for reply in client.batch(asked, deadline=deadline):
        refs, whole = _own(reply, drafts[0].ref)
        found |= refs
        unchecked = unchecked or not whole or listed.isdisjoint(refs)
    unseen = unseen or (browser and _in_left_out(client, found, listed, left_out, deadline))
    return found, walk_stop.UNCHECKED if unchecked else walk_stop.UNSEEN if unseen else ""


def _by_now(
    client: AtspiClient,
    drafts: Sequence[_Draft],
    found: set[Ref],
    toolkit: tuple[str, str],
    deadline: float,
) -> tuple[bool, bool]:
    """Ask the listed fields and the parts of *found* what they are by now, and correct the drafts.
    Whether one is a password field that the walk did not read as one, and whether one is silent.

    A field that hides its text becomes a password field. One that does not say what it is, or is
    gone, keeps no text: a page can have put another field in its place. Where the toolkit is not
    proven, a field passes only while it offers Copy or Cut. A browser also names a label, a table
    cell or a button after the text of a field, and names it anew when the field hides its text. So
    beside a field that is or may be a password field every part gives its name again, and one with
    another name keeps no text that was read before.
    """
    told = {part.ref for part in drafts if part.secure_reason or part.role == ROLE_VIEWPORT}
    fields = [part.ref for part in drafts if part.role in FIELD_ROLES and part.ref not in told]
    asks = list(found.union(fields) - told)
    calls = [_call(ref, IFACE_ACCESSIBLE, "GetRole") for ref in asks]
    calls += [_call(ref, IFACE_ACCESSIBLE, "GetState") for ref in fields]
    offers = [  # every action: one that is gone moves the next ones up
        (part.ref, at)
        for part in drafts
        if not (toolkit_proven(toolkit) or COPY_CUT_ACTIONS.isdisjoint(part.action_names))
        for at in range(len(part.action_names))
    ]
    calls += [_call(ref, IFACE_ACTION, "GetName", "i", (at,)) for ref, at in offers]
    answers = client.batch(calls, deadline=deadline)
    roles = dict(zip(asks, map(_first_int, answers)))
    more = answers[len(asks) :]
    for ref, states in zip(fields, map(_states, more)):
        if roles[ref] != ROLE_PASSWORD_TEXT and (states is None or STATE_DEFUNCT in states):
            roles[ref] = None
    names = zip(offers, map(_first_str, more[len(fields) :]))
    copies = {ref for (ref, _), read in names if (read or "").strip().lower() in COPY_CUT_ACTIONS}
    lost = {ref for ref, _ in offers} - copies
    hidden = {ref for ref, role in roles.items() if role == ROLE_PASSWORD_TEXT}
    silent = {ref for ref, role in roles.items() if role is None}
    secure = hidden or silent or lost or any(part.secure_reason for part in drafts)
    if secure and _is_browser(toolkit):
        calls = [_get(part.ref, IFACE_ACCESSIBLE, "Name") for part in drafts]
        for part, read in zip(drafts, client.batch(calls, deadline=deadline)):
            name = atspi_text.name(_prop(read, str))
            if name != part.name:
                part.name, part.text, part.text_unread = name, "", True
    for part in drafts:
        if part.ref in hidden:
            part.role, part.secure_reason = ROLE_PASSWORD_TEXT, SECURE_PASSWORD
        elif part.ref in silent:
            part.name, part.text, part.value, part.text_unread = "", "", None, True
        elif part.ref in lost:  # no answer was Copy or Cut
            part.secure_reason = secure_verdict(
                part.role, part.interfaces, part.states, (), toolkit, complete=part.complete
            )
    return bool(hidden), bool(silent)


def _below(drafts: Sequence[_Draft], roles: frozenset[int]) -> set[int]:
    """Where the parts stand that lie below a part of the window that has one of *roles*."""
    below: set[int] = set()
    for part in drafts:  # a part comes after the one that holds it
        if part.parent in below or (part.parent > 0 and drafts[part.parent].role in roles):
            below.add(part.at)
    return below


def _browser(client: AtspiClient, toolkit: tuple[str, str], app: Ref, deadline: float) -> str:
    """The lowercased name of the toolkit. An app that gave none is asked for it again, and one that
    does not answer then counts as Chromium, whose window has to hold more than that of another."""
    if any(toolkit):
        return toolkit[0].strip().lower()
    call = _get(Ref(app.bus, ROOT_PATH), IFACE_APPLICATION, "ToolkitName")
    name = _prop(client.batch([call], deadline=deadline)[0], str)
    return "chromium" if name is None else name.strip().lower()


def _some(count: object) -> bool:
    return (_prop(count, int) or 0) > 0


def _told(client: AtspiClient, pages: Sequence[Ref], deadline: float) -> bool:
    """Whether each of *pages*, which held no parts, still holds none and has words of its own.

    Neither an address nor a size nor a place tells that there is nothing: a script can write a form
    into a blank page, and make a frame larger or move it into view before the browser says so.
    """
    calls = [
        ask
        for ref in pages
        for ask in (
            _get(ref, IFACE_TEXT, "CharacterCount"),
            # A part of a page is one of its characters, so the parts are counted after them.
            _get(ref, IFACE_ACCESSIBLE, "ChildCount"),
        )
    ]
    said = client.batch(calls, deadline=deadline)
    return all(
        _prop(parts, int) == 0 and _some(words) for words, parts in zip(said[::2], said[1::2])
    )


def _holder(reply: object, part: Ref) -> Ref | None:
    """The part that *part* lies in by this answer; None when it names none of the same app."""
    ref = _one_ref((_prop(reply, tuple),))
    return None if ref is None or ref.is_null or ref.bus != part.bus else ref


def _came_later(
    client: AtspiClient,
    around: set[Ref | None],
    found: set[Ref],
    listed: set[Ref],
    deadline: float,
) -> bool:
    """Whether one of some parts that the walk does not list, which lie in *around*, may have come
    into view once it had passed.

    None did where each way up meets a part that is not in *found*, so was out of view after the
    walk, and says that it still is. Any other way up does not tell.
    """
    for _ in range(MAX_TREE_DEPTH_LIMIT):
        asks = [ref for ref in around if ref is not None]
        if len(asks) < len(around) or not listed.isdisjoint(asks):
            return True
        calls = [_get(ref, IFACE_ACCESSIBLE, "Parent") for ref in asks]
        calls += [_call(ref, IFACE_ACCESSIBLE, "GetState") for ref in asks]
        said = client.batch(calls, deadline=deadline)
        around = {
            _holder(up, ref)
            for ref, up, states in zip(asks, said, map(_states, said[len(asks) :]))
            if ref in found or states is None or STATE_SHOWING in states or STATE_DEFUNCT in states
        }
        if not around:
            return False
    return True


def _no_page(
    client: AtspiClient,
    drafts: Sequence[_Draft],
    left_out: Sequence[_Draft],
    found: set[Ref],
    toolkit: tuple[str, str],
    deadline: float,
) -> tuple[bool, set[Ref]]:
    """Whether a browser's window can show a page, or a frame in one, that was not read, and what
    it shows by now that is none of those read: a page, a frame, or a field that hides its text.

    A browser draws a page before it lists its parts: until then Firefox's place for it holds
    nothing, and Chromium lists no page, or one without children and text. While a dialog of
    Chromium, or its search bar, has the focus, its window lists nothing else. And a page, a frame
    or a password field can come after the walk passed its place. So each page has to hold
    something, and the window names what it shows by now.

    A window of Firefox that is for no page has no place for one, and one of Chromium is a dialog.
    """
    window = drafts[0].ref
    browser = _browser(client, toolkit, window, deadline)
    places = [part for part in drafts if part.role in PAGE_PARTS] if browser in WEB_TOOLKITS else []
    # One that lists its window alone was started without accessibility for its pages.
    if browser == "chromium" and len(drafts) > 1 and drafts[0].role == ROLE_FRAME:
        apart = _below(drafts, INNER_WINDOW_ROLES)
        if all(part.at in apart for part in places):
            return True, set()
    if not places:
        return False, set()
    # What a page holds can all be out of view. A frame on the screen shows its page.
    full = {part.parent for part in left_out if drafts[part.parent].role in PAGE_ROLES}
    full.update(part.at for part in places if part.kids)
    # A page that counts parts and lists none was not read.
    if any(
        part.at not in full and (part.role == ROLE_INTERNAL_FRAME or part.child_count)
        for part in places
    ):
        return True, set()
    calls = [_named(window, STATE_SHOWING, ROLE_PASSWORD_TEXT, *PAGE_PARTS)]
    # Counted after that answer: a page that it names can have lost the parts that were read.
    calls += [_get(part.ref, IFACE_ACCESSIBLE, "ChildCount") for part in places]
    reply, *counts = client.batch(calls, deadline=deadline)
    emptied = any(part.at in full and not _some(count) for part, count in zip(places, counts))
    shown, whole = _own(reply, window)
    read, listed = {part.ref for part in places}, {part.ref for part in drafts}
    # In a part that the walk left out: `_ask` had it named, with all that it shows by then.
    other = list(shown - listed)
    if emptied or not whole or not read <= shown or not found.issuperset(other):
        return True, shown - read
    bare: dict[Ref, int | None] = {p.ref: p.role for p in places if p.at not in full}
    calls = [
        ask
        for ref in other
        for ask in (
            _call(ref, IFACE_ACCESSIBLE, "GetRole"),
            _get(ref, IFACE_ACCESSIBLE, "ChildCount"),
            _get(ref, IFACE_ACCESSIBLE, "Parent"),
        )
    ]
    said = client.batch(calls, deadline=deadline)
    around = [_holder(up, ref) for ref, up in zip(other, said[2::3])]
    if _came_later(client, set(around), found, listed, deadline):
        return True, shown - read
    roles = dict(zip(other, map(_first_int, said[::3])))
    framed = {up for role, up in zip(roles.values(), around) if role in PAGE_ROLES}
    for (ref, role), count in zip(roles.items(), said[1::3]):
        if not (ref in framed if role == ROLE_INTERNAL_FRAME else _some(count)):
            bare[ref] = role
    # Only a page is told by what it says of itself. A frame without one is not, however small: it
    # gets its page and its size in any order, and the tree says both later than the screen.
    told = PAGE_ROLES.issuperset(bare.values()) and _told(client, list(bare), deadline)
    return not told, shown - read


def check(
    client: AtspiClient,
    scan: _Scan,
    left_out: Sequence[_Draft],
    toolkit: tuple[str, str],
    deadline: float,
) -> tuple[bool, str]:
    """Whether the window has a password field that the walk did not read as one, and the code of
    :func:`_ask` or ``NO_PAGE``. A window that gets no picture as it is, because its walk was cut,
    is not asked any further."""
    cut = scan.truncated or scan.depth_truncated
    found, stop = (set(), "") if cut else _ask(client, scan.drafts, left_out, toolkit, deadline)
    hides, silent = _by_now(client, scan.drafts, found, toolkit, deadline)
    if silent and not cut:
        stop = walk_stop.UNCHECKED
    withheld = cut or hides or stop == walk_stop.UNCHECKED
    withheld = withheld or any(part.secure_reason for part in scan.drafts)
    if not withheld:  # last, so that the picture comes right after it
        unread, more = _no_page(client, scan.drafts, left_out, found, toolkit, deadline)
        if more:
            hides, silent = _by_now(client, scan.drafts, more, toolkit, deadline)
        if unread or silent:
            stop = walk_stop.NO_PAGE
    return hides, stop
