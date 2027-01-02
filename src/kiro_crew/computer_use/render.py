"""Text rendering of app lists and accessibility snapshots.

The rendered text is the ONLY thing a model ever sees from computer use: the MCP
transport (``validation.build_tool_response``) emits
``{"content":[{"type":"text","text":...}]}`` and cannot express an image block,
so "tree first, relay the screenshot as a path" is a property of the transport
rather than a policy someone can regress.

Two invariants this module enforces, both asserted by tests:

* Every credential goes out of the texts of a tree or an app list before any of them is
  cut or placed (:mod:`credential_fields`), and every public renderer ENDS with
  :func:`policy.redact_result`, so no path can emit an unredacted tree. The one thing appended after it is ``render_tree``'s
  screenshot note, which holds only this package's own spool path and numbers
  (see the comment there for why it must skip redaction).
* A ``secure`` record renders :data:`SECURE_PLACEHOLDER` and NEVER its value
  bytes — not truncated, not masked-with-a-hint, not at all.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

import bisect
import itertools
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from kiro_crew.computer_use import credential_fields, policy, tree_cut, walk_stop
from kiro_crew.computer_use.types import (
    CAPTURE_FAILED_NOTE,
    DEPTH_NOTE,
    FOCUS_MARKER,
    FOCUS_NOTE,
    IMAGE_OMITTED_NOTES,
    MAX_TEXT_LIMIT,
    NO_APPS_NOTE,
    NO_CAPTURE_ROUTE_CUT_NOTE,
    NO_CAPTURE_ROUTE_NOTE,
    OFF_HIDDEN,
    OFF_MINIMIZED,
    OFF_NO_WINDOW,
    OMITTED_MINIMIZED,
    OMITTED_NO_CAPTURE_ROUTE,
    PAGE_UNSEEN_NOTES,
    SCREENSHOT_NOTE,
    SCREENSHOT_SCALE,
    SCREENSHOT_SCALE_NOTE,
    SECURE_PLACEHOLDER,
    SECURE_WINDOW_NOTE,
    SELECTION_NOTE,
    TREE_COMPLETE_CLAIM,
    TREE_INDENT,
    UNLISTED_ACTIONS,
    UNLISTED_APPS_NOTE,
    WINDOW_ORIGIN_NOTE,
    AppRef,
    ElementRec,
    Snapshot,
)
from kiro_crew.imessage.plaintext import _grapheme_boundary, _grapheme_end

# Bytes-per-unit ladder for the human-readable screenshot size. Kept local: it
# is presentation, not business logic.
_KIB = 1024.0
_MIB = _KIB * _KIB

#: Per-field cap for the ``computer_list_apps`` listing. An app name, bundle id or
#: window title is one line item here, so this bounds a single hostile app from
#: crowding out the rest of the list; the flattening it comes with (see ``_clip``)
#: is what stops an embedded newline forging additional entries.
_APP_FIELD_LIMIT = 200

#: A window's own frame, as each walk lists it. macOS lists the window row, the
#: title-bar buttons by subrole and the title text; Windows lists the title bar. A
#: title-bar button's or the title bar's whole subtree is frame too.
FRAME_WINDOW_ROLE = "AXWindow"
FRAME_TITLE_ROLE = "AXStaticText"
FRAME_SUBTREE_ROLES: frozenset[str] = frozenset({"TitleBar"})
FRAME_SUBTREE_SUBROLES: frozenset[str] = frozenset(
    {"AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton"}
)
#: Ends a tree whose walk listed nothing, or nothing but the window's frame, and
#: names the way in, since another read of a drawn window shows the same rows.
DRAWN_CONTENT_NOTE = (
    "(no accessible elements{besides}: the content is drawn, as on a canvas, a game, a "
    "WebGL page or a remote screen, or its tree is not ready. Read once more; if it "
    "stays so, click by screen x and y from the screenshot)"
)
FRAME_BESIDES = " besides the window frame"

#: The longest a whole reply may be, by :func:`reply_length`. KAS gives its model a tool
#: result only while it is under 30,000 UTF-16 units: from there on it saves the text to
#: a file and shows the first and last 500, so the model sees no tree at all. No engine
#: here is known to cut sooner, so every session gets this one, 1,000 under.
REPLY_LIMIT = 29_000
#: Room left under :data:`REPLY_LIMIT` for what the dispatcher writes around a tree: an
#: action's own line, its pointer, focus and effect notes, and the observation notes.
RESPONSE_RESERVE = 4_000
#: The most one rendered tree takes, its notes and screenshot line included.
TREE_RESPONSE_BUDGET = REPLY_LIMIT - RESPONSE_RESERVE
#: The most characters of what a reply writes ahead of a tree (:func:`fit_ahead`), well
#: inside :data:`RESPONSE_RESERVE` with the line that heads the tree.
AHEAD_LIMIT = 2_000
#: The most characters of a title :func:`describe_record` quotes.
DESCRIBE_TITLE_LIMIT = 120
#: Says what a tree over :data:`TREE_RESPONSE_BUDGET` leaves out, why, and what changes
#: it. The rows left out are not cached either, so their indices are refused.
RESPONSE_CUT_NOTE = (
    "[tree cut to {shown} of {total} elements to fit the response size: the focus and "
    "selection, what is in view and the first rows of each list come first. The rest, "
    "counted on the … lines, is not shown and its indices are refused. Scroll to bring "
    "other rows into view; a lower text_limit fits more rows]"
)
#: Ends an application list over :data:`TREE_RESPONSE_BUDGET`.
APPS_CUT_NOTE = (
    "… {count} more, not listed for length. Each still answers to its name; a name that "
    "several share takes the first of them."
)
#: What a tree over the budget gives each title of its header, its selection, and one row.
#: Together they leave room for rows whatever the window says.
TITLE_SHARE = 1_000
SELECTION_SHARE = 6_000
ROW_SHARE = 4_000
#: The most characters a cached text keeps, before the mark that it was cut.
_KEPT = MAX_TEXT_LIMIT
#: Stands for the value of a field, to learn whether its label is a credential's.
_ANY_VALUE = "Kx7Kx7Kx7Kx7"
#: The most characters of a role or subrole.
ROLE_LIMIT = 60
#: Ends a tree that no share could fit.
HARD_CUT_NOTE = "[the rest of this window's tree does not fit in one reply and is left out]"
#: How a redaction mark starts, after its bracket.
_MARK_START = "REDACTED"
#: How many times a tree is fitted anew because what it measured came out longer.
_FIT_ATTEMPTS = 8


@dataclass(frozen=True)
class TreeLines:
    """The lines of a complete rendered tree, cut from its redacted text.

    Only a tree that shows every record of a walk that was not cut has them, so each line
    is one row or one trailer line. ``refresh_diff`` compares two of them.
    """

    #: The redacted text the lines are cut from: the tree without its screenshot line.
    body: str
    #: The ``App=`` line, the window line when there is one, and the blank line.
    head: tuple[str, ...]
    #: One line per record, in the walk's order.
    rows: tuple[str, ...]
    #: The window origin, focus and selection lines, ``""`` where there is none.
    trailer: tuple[str, str, str]


class RenderedTree(str):
    """A rendered tree that also says which records it shows.

    It is the tree's ``str`` wherever text is read; only the caller that caches the
    walk reads :attr:`shown` and :attr:`lines`. Any string operation on it returns a
    plain ``str``.
    """

    #: The ``index`` of every record the text shows, or ``None`` when it shows all.
    shown: "frozenset[int] | None"
    #: The tree's lines when it is complete (:class:`TreeLines`), else ``None``.
    lines: "TreeLines | None"

    def __new__(
        cls,
        text: str,
        shown: "frozenset[int] | None" = None,
        lines: "TreeLines | None" = None,
    ) -> "RenderedTree":
        tree = super().__new__(cls, text)
        tree.shown = shown
        tree.lines = lines
        return tree


#: Follows an app or a window header whose window the person does not have on the screen.
OTHER_SPACE_MARK = " (not on the user's screen now)"
#: The same for an app without a window to see, by ``AppRef.off_screen``.
OFF_SCREEN_MARKS = {
    OFF_HIDDEN: " (hidden, not on the user's screen)",
    OFF_MINIMIZED: " (minimized, not on the user's screen)",
    OFF_NO_WINDOW: " (running, with no window open)",
}
#: Added when that window holds a web page. Measured with Chromium: the page takes text,
#: keys and ``sky_click`` at once, its picture stands still and its tree comes seconds late.
PAGE_ELSEWHERE_NOTE = (
    " It holds a web page, which is not redrawn there: there is no screenshot of it, and "
    "the text below can be some seconds old, so read again before you decide that something "
    'did not work. Click in the page with click_method "sky_click"; typing works'
)

#: Follows an app that has windows on another desktop which it does not hand out from this one.
MORE_AWAY_NOTE = " ({count} more window(s) on another desktop, with a name once the user is there)"

#: Follows an app that has more windows than are read of one, or did not list them all.
WINDOWS_CUT_NOTE = " (not all of its windows could be looked at, so some may have no name here)"


def where_mark(app: AppRef) -> str:
    """What says that the person does not see *app*'s window, or ``""``."""
    return OFF_SCREEN_MARKS.get(app.off_screen) or (OTHER_SPACE_MARK if app.other_space else "")


def render_apps(apps: "tuple[AppRef, ...]") -> str:
    """Render the on-screen application list.

    One line per app with the identity a subsequent ``app`` argument can match
    against. Ends with the redaction pass: window titles routinely carry
    document names, filesystem paths and volume names.
    """
    if not apps:
        return policy.redact_result(NO_APPS_NOTE)
    kind = "open" if any(where_mark(app) for app in apps) else "on-screen"
    count = sum(1 for app in apps if not app.named)
    lines = [f"{count} application(s) with {kind} windows:"]
    texts = credential_fields.clean_rows(
        [(app.named or app.name, app.bundle_id, app.window_title) for app in apps]
    )
    for app, (name, bundle_id, title) in zip(apps, texts):
        if app.named:
            # Never clipped: the end of the name says which window it is.
            lines.append(f'  - app="{name}": "{_clip(title, _APP_FIELD_LIMIT)}"{where_mark(app)}')
            continue
        app = replace(app, name=name, bundle_id=bundle_id, window_title=title)
        # Flattened for the same reason as the tree header: the name, bundle id and
        # window title all come from the target process and are one-per-line here,
        # so an embedded newline could forge extra "applications" in this list.
        parts = [_clip(app.name, _APP_FIELD_LIMIT) or "(unnamed)"]
        if app.bundle_id:
            parts.append(_clip(app.bundle_id, _APP_FIELD_LIMIT))
        parts.append(f"pid {app.pid}")
        line = f"- {parts[0]} [{', '.join(parts[1:])}]"
        if app.window_title:
            line += f' — "{_clip(app.window_title, _APP_FIELD_LIMIT)}"'
        line += where_mark(app)
        if app.more_away:
            line += MORE_AWAY_NOTE.format(count=app.more_away)
        if app.windows_cut:
            line += WINDOWS_CUT_NOTE
        lines.append(line)
    ends = list(itertools.accumulate(reply_length(line) + 1 for line in lines))
    keep = len(apps)
    while True:
        cut = [APPS_CUT_NOTE.format(count=len(apps) - keep)] if keep < len(apps) else []
        text = policy.redact_result("\n".join((*lines[: keep + 1], *cut, UNLISTED_APPS_NOTE)))
        over = reply_length(text) - TREE_RESPONSE_BUDGET
        if over <= 0 or keep == 0:
            return text
        # The apps whose lines sum up to what was too much, at least one.
        keep = max(0, bisect.bisect_right(ends, ends[keep] - over) - 1)


def render_tree(snap: Snapshot, *, text_limit: int) -> RenderedTree:
    """Render one snapshot: header, indented element tree, screenshot reference.

    *text_limit* caps each individual title/value string. It is applied per
    field rather than to the whole body so a single verbose node (a text area
    holding a whole document) cannot crowd out the rest of the tree.

    Shows only texts that every credential was taken out of (:func:`cleaned`), and ends
    with the redaction pass: accessibility values are arbitrary user content
    and can contain credentials verbatim.

    Fits in :data:`TREE_RESPONSE_BUDGET`. A longer tree keeps its header, its notes, its
    trailer and its screenshot line, and shows the rows ``tree_cut.wanted`` puts first
    (:func:`_fitted`), in the walk's order, followed by :data:`RESPONSE_CUT_NOTE`. Left to
    the engine, the model would get no more than the two ends of it. The caller narrows
    its cache to :attr:`RenderedTree.shown`, so an index the model never saw is refused.
    """
    snap = _headed(cleaned(snap))
    image_note = _render_image_note(snap)
    room = TREE_RESPONSE_BUDGET - (reply_length(image_note) + 2 if image_note else 0)
    body, shown = _redacted_tree(snap, room, text_limit=text_limit)
    if len(shown) < len(snap.elements) or snap.truncated or snap.depth_truncated:
        image_note = image_note.replace(TREE_COMPLETE_CLAIM, "")
    # The image note is appended AFTER the redaction pass, deliberately. This order
    # is load-bearing: ``TestScreenshotNoteStaysOutsideRedaction`` in
    # ``test/test_computer_use_snapshot.py`` pins both cases below, and fails if
    # redaction ever stops breaking them.
    #
    # It is 100% machine-generated by this package (our own spool path
    # ``shot-<epoch-ms>-<random>.jpeg`` under ``tempfile.gettempdir()``, two
    # integer dimensions and a byte count), so it carries no user data and needs no
    # redaction, and the path must reach the model byte-exact because it is the
    # only handle to the frame. Running it THROUGH redaction would put that path
    # at the mercy of the bare-secret-key heuristic, to which a path is one long
    # base64-alphabet run. The redactor withholds only the macOS per-user
    # directory id (``/var/folders/<2>/<30>/T``) that ``confstr`` reports for THIS
    # host, while the spool follows ``$TMPDIR``. So redaction still swallows the
    # path when the root's id is not the one ``confstr`` answers (or it answers
    # nothing), and when ``$TMPDIR`` is a randomly named directory nested under
    # the per-user root. The tree body above, which DOES carry arbitrary user
    # content, is still fully redacted.
    text = f"{body}\n\n{image_note}" if image_note else body
    if len(shown) == len(snap.elements):
        return RenderedTree(text, lines=_tree_lines(snap, body, text_limit=text_limit))
    return RenderedTree(text, frozenset(snap.elements[at].index for at in shown))


def cleaned(snap: Snapshot) -> Snapshot:
    """*snap* with every credential taken out of its rows and its selection.

    Called once, where a walk comes in (``service.snapshot``), so what is cached, shown,
    exported or named in a refusal is the same cleaned text, as long at most as the largest
    ``text_limit`` can show. The app's and the window's own titles stay as they are, since
    the window is recognised by them, and are shown as ``Snapshot.heading`` has them. A
    record whose texts changed keeps what it was known by (``ElementRec.identity``).
    """
    if snap.heading is not None:
        return snap
    picked, source = map(credential_fields.ends, (snap.selected_text, snap.selected_from))
    rows = [("", "") if rec.secure else (rec.title, rec.value) for rec in snap.elements]
    ahead = (snap.app.name, snap.app.bundle_id, snap.window_title)
    searched = [tuple(map(credential_fields.ends, row)) for row in (ahead, *rows)]
    heading, *texts, source_left, (selection,) = credential_fields.clean_rows(
        [*searched, (source,), (picked,)]
    )
    if source != snap.selected_from or _lost(picked, [(source,)], [source_left]):
        # A part of a credential, or where in so long a text it lies is not known.
        selection = credential_fields.WITHHELD
    elements = []
    for rec, (title, value) in zip(snap.elements, texts):
        title, value = _kept(rec.title if rec.secure else title), _kept(value)
        if (title, value) != (rec.title, rec.value):
            rec = replace(rec, title=title, value=value, identity=known_by(rec))
        elements.append(rec)
    name, bundle_id, window = (_kept(text) for text in heading)
    shown = _as_a_reply_shows(
        replace(
            snap,
            elements=tuple(elements),
            selected_text=_kept(selection) if snap.selected_text else "",
            selected_from="",
            heading=(name, bundle_id, window),
        )
    )
    # What stands in a row by itself can be selected, or be the window's title, too.
    left = [
        # As they were before they were cut to a length, where nothing else was taken out.
        pair if (rec.title, rec.value) == tuple(map(_kept, pair)) else (rec.title, rec.value)
        for pair, rec in zip(texts, shown.elements)
        if not rec.secure
    ]
    given = [row for row, rec in zip(searched[1:], snap.elements) if not rec.secure]
    if _lost(picked, given, left):
        shown = replace(shown, selected_text=credential_fields.WITHHELD)
    if shown.heading is not None and _lost(snap.window_title, given, left):
        shown = replace(shown, heading=(*shown.heading[:2], credential_fields.WITHHELD))
    return shown


def clean_selection(selected: str, around: str, names: str = "") -> str:
    """*selected*, which lies in the text *around* of the field that *names* name, as
    :func:`cleaned` has a window's: with no credential in it, and withheld when it is a part of
    one or its field is one for a credential. Its lines stay as they are."""
    # A name is a credential's when a value written behind one to four words of it that stand
    # together is taken out, as in "Enter your API key".
    labels = set()
    for row in names.splitlines():
        words = [
            word.strip(":*()[]\"'") for word in row.replace("-", " ").replace("_", " ").split()
        ]
        runs = [words[at : at + n] for at in range(len(words)) for n in range(1, 5)]
        labels |= {mark.join(run) for run in runs for mark in " _"}
    labelled = "\n".join(f"{label}: {_ANY_VALUE}" for label in sorted(labels))
    if credential_fields.clean(labelled) != labelled:
        return credential_fields.WITHHELD
    (left,), (kept,) = credential_fields.clean_rows([(around,), (selected,)])
    return credential_fields.WITHHELD if _lost(selected, [(around,)], [(left,)]) else kept


def _as_a_reply_shows(snap: Snapshot) -> Snapshot:
    """The cleaned *snap* without what the final pass would take out of its whole tree.

    A rule of the installed policy can match a label with its value as a line writes them.
    The text reply loses them there, so whoever reads the snapshot gets no more. This owns
    every text of it that can leave: of a line that changes, as little goes as is enough,
    and when two lines join no text is left. A field added to a line belongs here
    (``TestEveryTextThatLeaves``).
    """
    rows = [_render_record(rec, text_limit=0) for rec in snap.elements]
    text = _tree_text(_headed(snap), rows, list(range(len(rows))), text_limit=0)
    redacted = policy.redact_result(text)
    if redacted == text:
        return snap
    if redacted.count("\n") != text.count("\n"):
        return _without_texts(snap)
    assert snap.heading is not None
    mark = credential_fields.WITHHELD
    name, bundle_id, title = snap.heading
    for heading in ((name, bundle_id, title), (name, bundle_id, mark), (mark, mark, mark)):
        shown = _headed(replace(snap, heading=heading))
        if _stays(f"App={shown.app.label}\n{_window_header(shown, text_limit=0)}"):
            break
    selection = snap.selected_text
    if selection and not _stays(SELECTION_NOTE.format(text=_one_line(selection))):
        selection = mark
    elements = []
    for rec in snap.elements:
        for fewer in _with_less(rec):
            if _stays(f"{_render_record(fewer, text_limit=0)}\n{describe_record(fewer)}"):
                break
        elements.append(fewer)
    return replace(snap, elements=tuple(elements), heading=heading, selected_text=selection)


def _stays(line: str) -> bool:
    return policy.redact_result(line) == line


def _with_less(rec: ElementRec) -> "Iterator[ElementRec]":
    """*rec*, then without its value, its title, its actions and its role, one after
    another, known by what the app gave it all the while."""
    yield rec
    mark = credential_fields.WITHHELD
    if rec.value:
        rec = replace(rec, value=mark, identity=known_by(rec))
        yield rec
    if rec.title:
        rec = replace(rec, title=mark, identity=known_by(rec))
        yield rec
    yield (rec := replace(rec, actions=()))
    yield replace(rec, role="", subrole="")


def _lost(
    part: str, before: "Sequence[tuple[str, ...]]", after: "Sequence[tuple[str, ...]]"
) -> bool:
    """Whether *part* stands fewer times in the texts *after* than *before*, or holds one
    that was withheld whole."""
    if not part.strip():
        return False
    if _times(after, part) < _times(before, part):
        return True
    flat = "".join(part.split())
    texts = zip((t for row in before for t in row), (t for row in after for t in row))
    return any(
        left == credential_fields.WITHHELD != given and "".join(given.split()) in flat
        for given, left in texts
        if given.strip()
    )


def _times(rows: "Sequence[tuple[str, ...]]", part: str) -> int:
    """How often the texts of *rows*, read on from one to the next, hold *part*, whatever
    white space stands in either."""
    whole = "".join(" ".join(text for row in rows for text in row).split())
    return whole.count("".join(part.split()))


def _kept(text: str) -> str:
    """*text* as it is cached: one so long that no reply shows its end is one line, cut."""
    flat = text if len(text) <= _KEPT else _one_line(text)
    return flat if len(flat) <= _KEPT else _cut(flat, _KEPT) + "…"


def known_by(rec: ElementRec) -> tuple[str, str]:
    """Keys of the title and the value the app gave *rec*, whatever is left of them here."""
    text_key = credential_fields.text_key
    return rec.identity or (text_key(rec.title), text_key(rec.value))


def _redacted_tree(snap: Snapshot, room: int, *, text_limit: int) -> tuple[str, list[int]]:
    """The text of *snap*, whose texts hold no credential, in *room*, and the positions of
    the records it shows.

    The final pass reads the finished text. Each row is a line, so a match that joins two
    lines would put one row's frame behind another's index: then no text is shown at all.
    """
    for source in (snap, _headed(_without_texts(snap))):
        left = room
        for _ in range(_FIT_ATTEMPTS):
            text, shown = _fitted(source, left, text_limit=text_limit)
            body = policy.redact_result(text)
            if body.count("\n") != text.count("\n"):
                break
            over = reply_length(body) - room
            if over <= 0:
                return body, shown
            left = reply_length(text) - over
    return HARD_CUT_NOTE, []


def _headed(snap: Snapshot) -> Snapshot:
    """The cleaned *snap* with the app's and the window's titles as they are shown."""
    assert snap.heading is not None
    name, bundle_id, title = snap.heading
    return replace(snap, app=replace(snap.app, name=name, bundle_id=bundle_id), window_title=title)


def _without_texts(snap: Snapshot) -> Snapshot:
    """*snap* with ``credential_fields.WITHHELD`` for each text of it that is shown."""

    def held(text: str) -> str:
        return credential_fields.WITHHELD if text else ""

    return replace(
        snap,
        heading=(held(snap.app.name), held(snap.app.bundle_id), held(snap.window_title)),
        elements=tuple(
            replace(rec, title=held(rec.title or rec.value), value="", identity=known_by(rec))
            for rec in snap.elements
        ),
        selected_text=held(snap.selected_text),
    )


def _fitted(snap: Snapshot, room: int, *, text_limit: int) -> tuple[str, list[int]]:
    """The text of *snap* in *room*, and the positions of the records it shows.

    A tree that fits is written as it is. In one that does not, the titles and the
    selection take no more than their own share, and no row more than :data:`ROW_SHARE`: a
    longer one keeps its index, role and actions and loses the end of its texts. When that
    is enough every row stays. Otherwise what is left goes to the rows in
    ``tree_cut.wanted``'s order.
    """
    every = list(range(len(snap.elements)))
    rows = [_render_record(rec, text_limit=text_limit) for rec in snap.elements]
    text = _tree_text(snap, rows, every, text_limit=text_limit)
    if reply_length(text) <= room:
        return text, every
    # Only a header or a row of odd texts needs smaller shares than the first.
    for part in (1, 4, 16, 64):
        cut, most = _edges_cut(snap, part), ROW_SHARE // part
        rows = [_render_record(rec, text_limit=text_limit, most=most) for rec in snap.elements]
        text = _tree_text(cut, rows, every, text_limit=text_limit)
        if reply_length(text) <= room:
            return text, every
        costs = [reply_length(row) + 1 for row in rows]
        order = tree_cut.wanted(snap, costs)
        left = room - reply_length(_tree_text(cut, rows, [], text_limit=text_limit))
        # Each gap adds a line, so each try gives the rows what they took, less what the
        # text was over.
        for _ in range(_FIT_ATTEMPTS):
            shown = tree_cut.pack(order, costs, left)
            text = _tree_text(cut, rows, shown, text_limit=text_limit)
            over = reply_length(text) - room
            if over <= 0:
                return text, shown
            left = min(left, sum(costs[at] for at in shown)) - over
    return HARD_CUT_NOTE, []


def _edges_cut(snap: Snapshot, part: int) -> Snapshot:
    """*snap* with its titles and selection cut to one *part*-th of their share."""
    title = TITLE_SHARE // part
    app = replace(
        snap.app,
        name=_clip_units(snap.app.name, title),
        bundle_id=_clip_units(snap.app.bundle_id, title),
    )
    return replace(
        snap,
        app=app,
        window_title=_clip_units(snap.window_title, title),
        selected_text=_clip_units(snap.selected_text, SELECTION_SHARE // part),
    )


def _clip_units(text: str, limit: int) -> str:
    """*text* on one line, cut to about *limit* by :func:`reply_length`."""
    flat = _one_line(text)
    return flat if reply_length(flat) <= limit else f"{_cut_units(flat, limit)}…"


def _cut_units(text: str, limit: int) -> str:
    """The start of *text* in *limit*, by :func:`reply_length`."""
    chars = max(1, limit)
    while chars > 1 and reply_length(text[:chars]) > limit:
        chars = chars * 3 // 4
    return _cut(text, chars)


def _cut(text: str, chars: int) -> str:
    """The first *chars* of *text*, with no cluster or redaction mark cut in two."""
    if len(text) <= chars:
        return text
    end = _grapheme_boundary(text, chars) or chars
    opened = max(text.rfind(mark, 0, end) for mark in "[<")
    if opened >= 0 and text[opened + 1 :][: len(_MARK_START)].upper() == _MARK_START:
        closed = text.find("]" if text[opened] == "[" else ">", opened)
        if closed >= end:
            return text[:opened]
    return text[:end]


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _tree_lines(snap: Snapshot, body: str, *, text_limit: int) -> "TreeLines | None":
    """*body*'s lines, when it shows a whole walk with one line per row.

    ``None`` for a walk cut by its budget or depth, whose notes sit between the rows
    and the trailer, and for a tree with a drawn-content note.
    """
    if snap.truncated or snap.depth_truncated:
        return None
    lines = body.split("\n")
    head = 3 if _window_header(snap, text_limit=text_limit) else 2
    slots = _trailer_slots(snap, text_limit=text_limit)
    tail = sum(1 for slot in slots if slot)
    rows = len(snap.elements)
    if len(lines) != head + rows + (tail + 1 if tail else 0):
        return None
    shown = iter(lines[len(lines) - tail :])
    origin, focus, selection = (next(shown) if slot else "" for slot in slots)
    return TreeLines(
        body=body,
        head=tuple(lines[:head]),
        rows=tuple(lines[head : head + rows]),
        trailer=(origin, focus, selection),
    )


def _tree_text(snap: Snapshot, rows: list[str], shown: list[int], *, text_limit: int) -> str:
    """The unredacted text of *snap* showing the *rows* at the positions *shown*."""
    lines: list[str] = [f"App={snap.app.label}"]
    header = _window_header(snap, text_limit=text_limit)
    if header:
        lines.append(header)
    lines.append("")

    lines.extend(tree_cut.shown_lines(snap.elements, rows, shown))
    if len(shown) < len(rows):
        lines.append(RESPONSE_CUT_NOTE.format(shown=len(shown), total=len(rows)))

    if not snap.elements:
        lines.append(DRAWN_CONTENT_NOTE.format(besides=""))
    elif _frame_only(snap):
        lines.append(DRAWN_CONTENT_NOTE.format(besides=FRAME_BESIDES))
    if snap.truncated:
        note = walk_stop.truncated_note(snap, response_cut=len(shown) < len(rows))
        if note:
            lines.append(note)
    if snap.depth_truncated:
        lines.append(DEPTH_NOTE.format(depth=_max_depth(snap)))
    trailer = _trailer(snap, text_limit=text_limit)
    if trailer:
        # Blank separator: these lines are ABOUT the tree, not nodes in it, and
        # without the gap the origin note reads as a sibling of the last element.
        lines.append("")
        lines.extend(trailer)
    return "\n".join(lines)


def _frame_only(snap: Snapshot) -> bool:
    """Whether every record of *snap*'s whole walk is the window's own frame.

    Both walks list a record before the records inside it, each one level deeper, so
    a frame control's subtree is the run of deeper records after it. A walk cut by its
    budget, its depth or its deadline may have stopped before the content, and says so
    in its own note instead.
    """
    if not snap.elements or snap.truncated or snap.depth_truncated:
        return False
    inside = -1
    for rec in snap.elements:
        if 0 <= inside < rec.depth:
            continue
        inside = -1
        if rec.role in FRAME_SUBTREE_ROLES or rec.subrole in FRAME_SUBTREE_SUBROLES:
            inside = rec.depth
        elif rec.role == FRAME_WINDOW_ROLE:
            continue
        elif not (
            rec.role == FRAME_TITLE_ROLE
            and snap.window_title
            and snap.window_title in (rec.value, rec.title)
        ):
            return False
    return True


def fingerprint(rec: ElementRec) -> str:
    """Stable identity of an element, for drift detection between walks.

    Compared before every mutating action: if the record now sitting at an index
    fingerprints differently from the one the model was shown, the tree moved
    under it and the action is refused rather than applied to the wrong widget.

    Role, subrole and title are included because those are what a model reasons
    about ("the Save button"), and a change in any of them means a different
    control. ``value`` is deliberately EXCLUDED: a text field's value changes as
    the user types without the control's identity changing at all, and folding
    it in would refuse almost every legitimate action. A secure record
    contributes only its role/subrole/title, so fingerprinting never reads
    credential bytes.

    The title is the one the app gave, whatever of it is shown, and counts by its key.
    """
    return f"{rec.role}|{rec.subrole}|{known_by(rec)[0]}"


def describe_record(rec: ElementRec) -> str:
    """Short human/model-facing identity used in drift and failure messages.

    The title is clipped to :data:`DESCRIBE_TITLE_LIMIT` and kept on one line: a drift
    refusal names two records ahead of the window's tree, in the room
    :data:`RESPONSE_RESERVE` leaves, and a title is the desktop's text.
    """
    label = clip_alone(rec.role, ROLE_LIMIT) or "?"
    if rec.subrole:
        label += f"/{clip_alone(rec.subrole, ROLE_LIMIT)}"
    if rec.secure:
        return f"{label} {SECURE_PLACEHOLDER}"
    title = rec.title.strip() or (rec.value if rec.described else "")
    if title := rec.value if rec.iconic else title:
        return f'{label} "{clip_alone(title, DESCRIBE_TITLE_LIMIT)}"'
    return label


def _named(rec: ElementRec, *, text_limit: int) -> str:
    """A record's label and content as its line shows them, each clipped to *text_limit*."""
    text = ""
    label = rec.title or rec.value
    if label:
        text += f' "{_clip(label, text_limit)}"'
    if rec.title and rec.value and rec.value != rec.title:
        # A named field's CONTENT, which the label alone would hide: an editor named
        # "Text Editor" holding typed text must show that text, or the model cannot
        # read back what it typed.
        text += f' = "{_clip(rec.value, text_limit)}"'
    return text


def record_words(rec: ElementRec, *, text_limit: int) -> str:
    """A record as its role, its label and its state, with no index, action or frame.

    The words of :func:`_render_record`'s line for a reader that is not given the line
    itself (``structured``). A secure record is its role and :data:`SECURE_PLACEHOLDER`.
    Not redacted: the caller redacts every record's words in one pass.
    """
    if rec.secure:
        return f"{rec.short_role} {SECURE_PLACEHOLDER}"
    line = rec.short_role + _named(rec, text_limit=text_limit)
    if not rec.enabled:
        line += " (disabled)"
    if rec.traits:
        line += f" ({', '.join(rec.traits)})"
    return line


def _render_record(rec: ElementRec, *, text_limit: int, most: int = 0) -> str:
    """One tree line: ``<indent><index> <role> "<title>" [<actions>] <traits> <frame>``.

    A switch, a check box and a radio button say ``on``, ``off`` or ``mixed`` ahead of the
    traits, when the record has their state (``ElementRec.on_state``).

    A line longer than *most*, when that is set, loses the end of its texts, and what
    stands after them too when that alone is more than half of it.

    ``<actions>`` leaves out :data:`UNLISTED_ACTIONS`, and a frame that prints as
    ``0x0`` is left out.

    Field order is chosen so the two things a model needs to DECIDE come first (the
    index it will address and the label it is matching against) and the two things it
    needs to ACT come last (traits, then geometry). A model scanning for "the Save
    button" reads left-to-right and can stop at the title.
    """
    head = f"{TREE_INDENT * rec.depth}{rec.index} {_role(rec)}"
    if rec.secure:
        # THE security-critical branch. A secure record's value is never
        # rendered — and neither is its title, because a password field's title
        # is sometimes the account name it belongs to. The placeholder alone
        # tells the model an element exists and is unusable. No traits and no
        # frame either: `editable` would confirm the box accepts input, and a
        # rect locates it on screen for a coordinate click.
        return f"{head} {SECURE_PLACEHOLDER}"
    texts, end = _named(rec, text_limit=text_limit), ""
    listed = [name for name in rec.actions if name not in UNLISTED_ACTIONS]
    if listed:
        end += f" [{', '.join(listed)}]"
    if not rec.enabled:
        end += " (disabled)"
    # A tab that is not selected needs no word, as a row does not.
    state = rec.on_state
    words = (*((state,) if rec.on or state in ("off", "mixed") else ()), *rec.traits)
    if words:
        end += f" ({', '.join(dict.fromkeys(words))})"
    if rec.focused:
        # Marked inline rather than only in the trailing summary line: the summary
        # says WHICH element has focus, this says "this one" at the point the model
        # is already reading. Both, because a truncated tree may cut the summary's
        # target while still showing this line.
        end += f" {FOCUS_MARKER}"
    if rec.frame is not None and _has_size(rec.frame):
        end += " " + _render_frame(rec.frame)
    if not most or reply_length(head + texts + end) <= most:
        return head + texts + end
    if reply_length(end) > most // 2:
        end = ""
    return f"{head}{_cut_units(texts, most - reply_length(head + end))}…{end}"


def _role(rec: ElementRec) -> str:
    """*rec*'s compact role. An app can name a role of its own, of any length."""
    role = rec.short_role
    return role if len(role) <= ROLE_LIMIT else clip_alone(role, ROLE_LIMIT)


def _has_size(frame: tuple[float, float, float, float]) -> bool:
    """False for a frame that prints as ``0x0``: no point of it can be clicked."""
    return round(frame[2]) != 0 or round(frame[3]) != 0


def _trailer(snap: Snapshot, *, text_limit: int) -> list[str]:
    """The lines that follow the tree: window origin, focus, selection.

    All three are ABOUT the tree rather than part of it, so they go after it — and
    they are returned as a list (rather than appended in place) so the ordering is
    stated in one place and testable without rendering a whole snapshot.

    Included in the redaction pass with the tree body, unlike the screenshot note:
    the selection is arbitrary user content and can contain a credential verbatim,
    which is exactly what redaction exists for.
    """
    return [line for line in _trailer_slots(snap, text_limit=text_limit) if line]


def _trailer_slots(snap: Snapshot, *, text_limit: int) -> tuple[str, str, str]:
    """The window origin, focus and selection lines in order, ``""`` where absent."""
    origin = focus = selection = ""
    if snap.window_bounds is not None:
        x, y, width, height = snap.window_bounds
        origin = WINDOW_ORIGIN_NOTE.format(
            x=round(x), y=round(y), width=round(width), height=round(height)
        )
    focused = next((rec for rec in snap.elements if rec.focused), None)
    if focused is not None:
        focus = FOCUS_NOTE.format(index=focused.index, label=describe_record(focused))
    if snap.selected_text:
        # Clipped and flattened like every other app-supplied string: a selection
        # can be a whole document, and its newlines would forge tree lines above.
        selection = SELECTION_NOTE.format(text=_clip(snap.selected_text, text_limit))
    return origin, focus, selection


def _render_frame(frame: tuple[float, float, float, float]) -> str:
    """``@ x=12,y=40 48x24`` — window-local position and size, integer pixels.

    Rounded to ints: sub-pixel precision is noise for a click target (Retina
    windows routinely sit on half-pixel boundaries) and doubles the width of every
    frame in the tree, which is real token cost across ~1,200 nodes.

    The ``@`` prefix and the ``WxH`` form are there to make the two pairs
    unmistakable — a bare ``12, 40, 48, 24`` reads as four unlabelled numbers, and
    a model that mixed up which pair was the size would aim at the wrong pixel.
    """
    x, y, width, height = frame
    return f"@ x={round(x)},y={round(y)} {round(width)}x{round(height)}"


def _window_header(snap: Snapshot, *, text_limit: int) -> str:
    """``Window: "<title>", App: <name>.`` — omitted when both are empty.

    Both fields go through :func:`_clip` for the SAME reason element titles do: a
    window title is attacker-controlled app content (a browser tab's
    ``document.title``, a filename, an email subject), and the tree's structure IS
    its indentation. An un-flattened title containing newlines can forge
    convincing tree lines below this header — complete with a plausible index the
    model will then address — or inject instruction-shaped text. The app name gets
    the same treatment: it comes from the same untrusted process.
    """
    parts: list[str] = []
    if snap.window_title:
        parts.append(f'Window: "{_clip(snap.window_title, text_limit)}"')
    if snap.app.name:
        parts.append(f"App: {_clip(snap.app.name, text_limit)}")
    if parts and where_mark(snap.app):
        parts[-1] += where_mark(snap.app)
        if snap.page_unseen:
            return ", ".join(parts) + "." + PAGE_ELSEWHERE_NOTE + "."
    return ", ".join(parts) + "." if parts else ""


def _render_image_note(snap: Snapshot) -> str:
    """The screenshot reference line, the suppression note, or ``""``.

    A window containing ANY secure element gets no screenshot at all, and the
    text says so: a password field's rendered pixels are a credential even
    though the tree redacted the value. Suppression is whole-window because
    there is no reliable way to blank a sub-rectangle of an already-encoded
    JPEG, and a partial redaction that missed would be worse than none.

    A TRUNCATED walk is announced for the same reason: ``capture_macos`` refuses
    on ``truncated``/``depth_truncated`` because a cut-off walk cannot prove the
    window holds no secure field ("unknown" behaves as "present"). Truncation is
    the NORMAL state for a Chromium/Electron window at the shipped 1200-node
    default, so without this note ``screenshot: true`` on Chrome or Slack would
    produce no image and no reason — the retry loop these notes exist to prevent.
    Checked before ``image_path`` so the explanation cannot be skipped, and after
    ``has_secure`` so a window that is both keeps the more specific reason.

    The truncation note fires **only when an image was actually REQUESTED**, which
    is what ``walk_budget.want_image`` answers. Every mutating action's refresh
    walk forces ``want_image=False`` by design, and truncation is routine — so an
    unconditional note would append "Screenshot suppressed … Re-run with a higher
    max_tree_nodes" to every successful click on a browser window, advertising the
    suppression of an image nobody asked for and naming an argument mutating tools
    do not even accept: the same retry loop pointed the other way. ``None`` (a
    snapshot a backend built directly, with no budget stamped) keeps the
    announcement, because there the request is unknown and a spurious note is
    cheaper than a silent omission.

    A capture that RAN and attached nothing is the third case: the backend stamps
    why on ``image_omitted`` as an ``OMITTED_*`` code (a blank frame, a minimized
    window, a failed capture, encode or spool) and this function picks the note,
    under the same two conditions: after the two refusals above, so a window that is
    also secure or truncated keeps the more specific reason, and only when an image
    was requested. A minimized window keeps its own reason over a cut: no larger budget
    gives it pixels. The code is mapped here rather than carried as text because this
    note is appended after redaction (see ``render_tree``), so every line it can
    produce must be one this module owns; an unrecognised code gets the generic
    failure note, because a stamp with no note is the silent omission again.

    ``OMITTED_NO_CAPTURE_ROUTE`` comes first instead: on a session with no capture
    route none runs whatever the window holds, so neither a password field nor a
    larger tree budget is the reason, and naming one would send the model to close a
    dialog or re-walk for a picture that never comes. Such a backend stamps the code
    on every snapshot, asked for an image or not, so the note also takes the secure
    note's place where that one shows with no image asked for (a refresh walk, or
    ``screenshot: false``). After a cut-off walk the note leaves out that the tree is
    complete (``NO_CAPTURE_ROUTE_CUT_NOTE``).
    """
    requested = snap.walk_budget is None or snap.walk_budget.want_image
    cut = snap.truncated or snap.depth_truncated
    no_route = snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE and not snap.image_path
    if no_route and (requested or snap.has_secure):
        return NO_CAPTURE_ROUTE_CUT_NOTE if cut else NO_CAPTURE_ROUTE_NOTE
    if snap.has_secure:
        return SECURE_WINDOW_NOTE
    if snap.walk_stop == walk_stop.UNSEEN or snap.image_omitted == OMITTED_MINIMIZED:
        cut = False  # it is not what keeps the picture back
    if not snap.image_path and cut and requested:
        return walk_stop.window_note(snap)
    if snap.page_unseen and requested:
        return PAGE_UNSEEN_NOTES[snap.page_unseen]
    if not snap.image_path:
        if snap.image_omitted and requested:
            return IMAGE_OMITTED_NOTES.get(snap.image_omitted, CAPTURE_FAILED_NOTE)
        return ""
    scale, conversion = _render_scale_note(snap)
    return SCREENSHOT_NOTE.format(
        path=snap.image_path,
        width=snap.image_width,
        height=snap.image_height,
        size=_human_bytes(len(snap.image_jpeg)),
        scale=scale,
        conversion=conversion,
    )


def _render_scale_note(snap: Snapshot) -> tuple[str, str]:
    """The scale and the image-pixel to screen-point conversion, or two ``""``.

    Emitted only when all four inputs are present and sane, because a WRONG
    conversion is worse than none: a model that applies a bad ratio clicks
    confidently in the wrong place, where a model given nothing falls back to an
    element frame. So every one of these is required —

    * ``window_bounds`` — the origin the conversion adds, and the window size it is
      relative to. ``None`` whenever the window rect could not be read;
    * a positive encoded width AND window width — the ratio's two terms;

    — and a single scale is published rather than one per axis. The encoder preserves
    aspect ratio (it scales by the LONG edge, see ``capture_*._encode_jpeg``), so the
    two ratios agree to within a rounding step, and printing two numbers that are
    always equal would invite a reader to believe they can differ.

    The ratio is taken from the WIDTH because that is the axis whose window value is
    unambiguous. A window's height includes its title bar on Windows and its
    ``PrintWindow`` render may exclude a shadow, so a height-derived ratio can
    disagree with the width by a pixel or two; there is no such ambiguity horizontally.
    """
    if snap.window_bounds is None:
        return "", ""
    x, y, win_width, win_height = snap.window_bounds
    if win_width <= 0 or snap.image_width <= 0:
        return "", ""
    scale = snap.image_width / float(win_width)
    size = SCREENSHOT_SCALE.format(
        scale=scale, win_width=round(win_width), win_height=round(win_height)
    )
    return size, SCREENSHOT_SCALE_NOTE.format(x=round(x), y=round(y), scale=scale)


def _max_depth(snap: Snapshot) -> int:
    """Deepest rendered depth — names the level the walk stopped at."""
    return max((rec.depth for rec in snap.elements), default=0)


def reply_length(text: str) -> int:
    """How long KAS measures *text*: UTF-16 units, after the transport's normalization."""
    return len(unicodedata.normalize("NFC", text).encode("utf-16-le", "surrogatepass")) // 2


def fit_ahead(text: str) -> str:
    """*text*, the redacted lines a reply writes ahead of a tree, in :data:`AHEAD_LIMIT`.

    A launch line, an action's line with its notes, or a refusal can quote a window
    title or an app name that nothing else bounds, and the tree under it may already
    take :data:`TREE_RESPONSE_BUDGET`: a longer text would push the reply past
    :data:`REPLY_LIMIT`. The middle goes, so the start still names the call and the end
    its notes and next step. Neither cut splits a grapheme cluster.
    """
    length = reply_length(text)
    if length <= AHEAD_LIMIT:
        return text
    # Text with characters the measure counts twice gets half as many of them.
    half = (AHEAD_LIMIT - 1) // (4 if length > len(text) else 2)
    start = _grapheme_boundary(text, half) or half
    return f"{text[:start]}…{text[_grapheme_end(text, len(text) - half):]}"


def _clip(text: str, limit: int) -> str:
    """Collapse newlines and clip to *limit* characters with an ellipsis marker.

    Newlines are collapsed because the tree's structure IS its indentation: a
    multi-line value would otherwise forge tree lines, letting page content
    masquerade as elements the model can address.

    *text* holds no credential: a cut through one would leave a part that the final pass
    lets through. A text no renderer has cleaned goes through :func:`clip_alone`. The cut
    does not fall inside a redaction mark either.

    The cut is pulled back to a grapheme-cluster boundary so a ZWJ family,
    flag, skin-tone, keycap or accented sequence is never split (this text is
    the user's own desktop, so non-Latin is the normal case).

    A leading cluster wider than the limit has no boundary below it, so the cut
    is the limit itself: a cluster that long is hostile or malformed input, and
    emitting it whole would let it defeat the cap this function exists to
    enforce — and this text reaches the model's context unbounded, since the
    accessibility fields it clips are never bounded anywhere else.
    """
    flat = _one_line(text)
    return _cut(flat, limit) + "…" if 0 < limit < len(flat) else flat


def clip_alone(text: str, limit: int) -> str:
    """:func:`_clip` for a text that is shown outside its tree, cleaned first."""
    return _clip(credential_fields.clean(text), limit)


def _human_bytes(size: int) -> str:
    """``24766`` -> ``24.2 KB``."""
    if size >= _MIB:
        return f"{size / _MIB:.1f} MB"
    if size >= _KIB:
        return f"{size / _KIB:.1f} KB"
    return f"{size} B"
