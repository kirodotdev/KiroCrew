"""Parts a walk left out because they do not say SHOWING, and that may be in view all the same.

Most of them are out of view. Two kinds of app also say it of parts that are in view:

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
its text while the walk runs.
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
    IFACE_COMPONENT,
    IFACE_VALUE,
    MANAGED_CHILD_LIMIT,
    ROLE_FILLER,
    ROLE_PASSWORD_TEXT,
    ROLE_SCROLL_BAR,
    ROLE_UNREADABLE,
    ROLE_VIEWPORT,
    SECURE_PASSWORD,
    STATE_DEFUNCT,
    STATE_MANAGES_DESCENDANTS,
    STATE_SHOWING,
    STATE_VISIBLE,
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

if TYPE_CHECKING:
    from kiro_crew.computer_use.atspi_tree import AtspiClient, Ref, _Draft, _Scan
    from kiro_crew.dbus_client import Call

IFACE_COLLECTION = "org.a11y.atspi.Collection"
#: The browsers' toolkits, by lowercased name. An app that did not give its name may be one of them.
WEB_TOOLKITS = frozenset({"chromium", "gecko", ""})
#: ``AtspiCollectionMatchType``. Roles are matched with ANY, and none given matches every part. For
#: ALL, bridges up to 2.38 compare the toolkit's own role number, which is another one.
MATCH_ALL = 1
MATCH_ANY = 2


def _is_browser(toolkit: tuple[str, str]) -> bool:
    return toolkit[0].strip().lower() in WEB_TOOLKITS


def _named(part: Ref, state: int, *roles: int, first: int = 0) -> Call:
    """The question for every part below *part* that is in *state* and has one of *roles*, or for
    the *first* ones among its own children."""
    words = [0, 0, 0]
    for role in roles:
        words[role // 32] |= 1 << role % 32
    rule: tuple[object, ...] = ([1 << state, 0], MATCH_ALL, {}, MATCH_ALL)  # states, attributes
    rule += (words, MATCH_ANY, [], MATCH_ALL, False)  # roles, interfaces, and not the opposite
    args = (rule, 1, first, not first)  # in the tree's order; 0 is all of them, True any depth
    return _call(part, IFACE_COLLECTION, "GetMatches", "(aiia{ss}iaiiasib)uib", args)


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
        named = _ref_list(reply)
        refs = [ref for ref in named or () if ref is not None and ref.bus == drafts[0].ref.bus]
        found.update(refs)
        if named is None or len(refs) < len(named) or listed.isdisjoint(refs):
            unchecked = True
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


def check(
    client: AtspiClient,
    scan: _Scan,
    left_out: Sequence[_Draft],
    toolkit: tuple[str, str],
    deadline: float,
) -> tuple[bool, str]:
    """Whether the window has a password field that the walk did not read as one, and the code of
    :func:`_ask`. A window whose walk was cut is not asked: it gets no picture as it is."""
    cut = scan.truncated or scan.depth_truncated
    found, stop = (set(), "") if cut else _ask(client, scan.drafts, left_out, toolkit, deadline)
    # Last, so that the picture comes right after it.
    hides, silent = _by_now(client, scan.drafts, found, toolkit, deadline)
    return hides, walk_stop.UNCHECKED if silent and not cut else stop
