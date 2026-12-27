"""Text rendering of app lists and accessibility snapshots.

The rendered text is the ONLY thing a model ever sees from computer use: the MCP
transport (``validation.build_tool_response``) emits
``{"content":[{"type":"text","text":...}]}`` and cannot express an image block,
so "tree first, relay the screenshot as a path" is a property of the transport
rather than a policy someone can regress.

Two invariants this module enforces, both asserted by tests:

* Every public renderer ENDS with :func:`policy.redact_result`, so no path can
  emit an unredacted tree. The one thing appended after it is ``render_tree``'s
  screenshot note, which holds only this package's own spool path and numbers
  (see the comment there for why it must skip redaction).
* A ``secure`` record renders :data:`SECURE_PLACEHOLDER` and NEVER its value
  bytes — not truncated, not masked-with-a-hint, not at all.

Pure: no ctypes, no I/O, no platform calls.
"""

from __future__ import annotations

import bisect
import itertools
from dataclasses import dataclass

from kiro_crew.computer_use import policy, walk_stop
from kiro_crew.computer_use.types import (
    AX_SHOW_MENU_ACTION,
    CAPTURE_FAILED_NOTE,
    DEPTH_NOTE,
    FOCUS_MARKER,
    FOCUS_NOTE,
    IMAGE_OMITTED_NOTES,
    NO_APPS_NOTE,
    NO_CAPTURE_ROUTE_CUT_NOTE,
    NO_CAPTURE_ROUTE_NOTE,
    OMITTED_NO_CAPTURE_ROUTE,
    SCREENSHOT_NOTE,
    SCREENSHOT_SCALE,
    SCREENSHOT_SCALE_NOTE,
    SECURE_PLACEHOLDER,
    SECURE_WINDOW_NOTE,
    SELECTION_NOTE,
    TREE_INDENT,
    UNLISTED_APPS_NOTE,
    UNLISTED_WINDOWS_NOTE,
    WINDOW_ORIGIN_NOTE,
    WINDOWS_HEADER,
    AppRef,
    ElementRec,
    Snapshot,
    WindowRef,
)
from kiro_crew.imessage.plaintext import _grapheme_boundary, _grapheme_end
from kiro_crew.validation_parts.input_bounds import MAX_RESPONSE_LEN

# Bytes-per-unit ladder for the human-readable screenshot size. Kept local: it
# is presentation, not business logic.
_KIB = 1024.0
_MIB = _KIB * _KIB

#: Per-field cap for the ``computer_list_apps`` and ``computer_list_windows``
#: listings. An app name, bundle id or window title is one line item here, so this
#: bounds a single hostile app from crowding out the rest of the list; the
#: flattening it comes with (see ``_clip``) is what stops an embedded newline
#: forging additional entries.
_APP_FIELD_LIMIT = 200

#: The macOS scroll-into-view action, named here because only a row's listing reads it.
AX_SCROLL_TO_VISIBLE_ACTION = "AXScrollToVisible"
#: Actions a row leaves out, though its record keeps them, so the click ladders and
#: ``computer_perform_action`` are unchanged. A web page in Chromium or WebKit
#: advertises both on nearly every node, which repeated the same 31 characters on most
#: rows of a page; the skill names them once instead.
UNLISTED_ACTIONS: frozenset[str] = frozenset({AX_SHOW_MENU_ACTION, AX_SCROLL_TO_VISIBLE_ACTION})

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

#: Room left under the transport's response cap for what the dispatcher writes around
#: a tree: an action's own line, its pointer, focus and effect notes, and the
#: observation notes. The transport keeps only the first ``MAX_RESPONSE_LEN``
#: characters, so a tree that filled the cap would lose its own notes and trailer.
RESPONSE_RESERVE = 4_000
#: The most characters one rendered tree takes, its notes and screenshot line included.
TREE_RESPONSE_BUDGET = MAX_RESPONSE_LEN - RESPONSE_RESERVE
#: The most characters of what a reply writes ahead of a tree (:func:`fit_ahead`), well
#: inside :data:`RESPONSE_RESERVE` with the line that heads the tree.
AHEAD_LIMIT = 2_000
#: The most characters of a title :func:`describe_record` quotes.
DESCRIBE_TITLE_LIMIT = 120
#: Says where a tree over :data:`TREE_RESPONSE_BUDGET` stops, why, and what changes it.
#: The rows after the cut are not cached either, so their indices are refused.
RESPONSE_CUT_NOTE = (
    "[tree cut after {shown} of {total} elements to fit the response size: the rest "
    "are not shown and their indices are refused. A lower text_limit fits more rows, "
    "and a lower max_tree_nodes ends the walk sooner]"
)
#: How many renders :func:`render_tree` measures before it shows no rows at all.
#: Redaction rewrites the joined text, so a cut planned from the rows' own lengths
#: can still render over; each render drops the overflow it measured.
_FIT_ATTEMPTS = 8


@dataclass(frozen=True)
class TreeLines:
    """The lines of a complete rendered tree, cut from its redacted text.

    Only a tree that shows every record of a walk that was not cut has them, and only
    when redaction left its line count alone, so each line is one row or one trailer
    line. ``refresh_diff`` compares two of them.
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


def render_apps(apps: "tuple[AppRef, ...]") -> str:
    """Render the on-screen application list.

    One line per app with the identity a subsequent ``app`` argument can match
    against. Ends with the redaction pass: window titles routinely carry
    document names, filesystem paths and volume names.
    """
    if not apps:
        return policy.redact_result(NO_APPS_NOTE)
    lines = [f"{len(apps)} application(s) with on-screen windows:"]
    for app in apps:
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
        lines.append(line)
    lines.append(UNLISTED_APPS_NOTE)
    return policy.redact_result("\n".join(lines))


def render_windows(app: AppRef, windows: "tuple[WindowRef, ...]") -> str:
    """Render one application's on-screen windows, in the order the driver gave.

    One line per window: the ``window_id`` that names it, the title, and the screen
    rect. The rect is what tells a 66x20 helper from the real document window, so
    it is shown even though the title usually suffices. Titles are redacted, then
    flattened and clipped (:func:`_clip_field`), and the whole listing ends with
    :data:`UNLISTED_WINDOWS_NOTE` and the redaction pass, for the same reasons as
    :func:`render_apps`.
    """
    label = _clip_field(app.bundle_id or app.name) or "(unnamed)"
    lines = [WINDOWS_HEADER.format(count=len(windows), app=label)]
    for win in windows:
        line = f"- window_id {win.window_id}"
        title = _clip_field(win.title)
        line += f' "{title}"' if title else " (untitled)"
        if win.bounds is not None:
            line += " " + _render_frame(win.bounds)
        lines.append(line)
    lines.append(UNLISTED_WINDOWS_NOTE)
    return policy.redact_result("\n".join(lines))


def _clip_field(text: str) -> str:
    """One listing field, redacted and then flattened and clipped (:func:`_clip`).

    Redacted FIRST: the clip can cut through a credential and leave a prefix too
    short for the redaction patterns to match, which the pass over the whole listing
    then lets through.
    """
    return _clip(policy.redact_result(text), _APP_FIELD_LIMIT)


def render_tree(snap: Snapshot, *, text_limit: int) -> RenderedTree:
    """Render one snapshot: header, indented element tree, screenshot reference.

    *text_limit* caps each individual title/value string. It is applied per
    field rather than to the whole body so a single verbose node (a text area
    holding a whole document) cannot crowd out the rest of the tree.

    Ends with the redaction pass — accessibility values are arbitrary user
    content and can contain credentials verbatim.

    Fits in :data:`TREE_RESPONSE_BUDGET` characters. A longer tree keeps its header,
    its notes, its trailer and its screenshot line, and shows rows from the top until
    the next one would not fit, followed by :data:`RESPONSE_CUT_NOTE`. Left to the
    transport, the cut would fall mid-row at ``MAX_RESPONSE_LEN`` and take the notes,
    the window origin and the screenshot path with it, while every index past it
    stays addressable. The caller narrows its cache to :attr:`RenderedTree.shown`, so
    an index the model never saw is refused.
    """
    rows = [_render_record(rec, text_limit=text_limit) for rec in snap.elements]
    ends = list(itertools.accumulate(len(row) + 1 for row in rows))
    image_note = _render_image_note(snap)
    room = TREE_RESPONSE_BUDGET - (len(image_note) + 2 if image_note else 0)
    # Redaction rewrites the joined text, so each try measures what it returns and
    # drops the overflow it measured, a whole row at a time.
    keep = len(rows)
    for _ in range(_FIT_ATTEMPTS):
        body = policy.redact_result(_tree_text(snap, rows[:keep], text_limit=text_limit))
        over = len(body) - room
        if over <= 0 or keep == 0:
            break
        keep = bisect.bisect_right(ends, ends[keep - 1] - over)
    else:
        keep = 0
        body = policy.redact_result(_tree_text(snap, [], text_limit=text_limit))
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
    if keep == len(rows):
        return RenderedTree(text, lines=_tree_lines(snap, body, text_limit=text_limit))
    return RenderedTree(text, frozenset(rec.index for rec in snap.elements[:keep]))


def _tree_lines(snap: Snapshot, body: str, *, text_limit: int) -> "TreeLines | None":
    """*body*'s lines, when it shows a whole walk with one line per row.

    ``None`` for a walk cut by its budget or depth, whose notes sit between the rows
    and the trailer, and whenever the text is not one line per row: a drawn-content
    note, or redaction that changed the line count. A credential match that spans a
    line break joins the lines it covers, so no line can be read as one row any more.
    A cut walk is refused by its flags as well, since one such join can make its note
    and its rows count as a whole walk's.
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


def _tree_text(snap: Snapshot, rows: list[str], *, text_limit: int) -> str:
    """The unredacted text of *snap* showing *rows*, the first of its records."""
    lines: list[str] = [f"App={snap.app.label}"]
    header = _window_header(snap, text_limit=text_limit)
    if header:
        lines.append(header)
    lines.append("")

    lines.extend(rows)
    if len(rows) < len(snap.elements):
        lines.append(RESPONSE_CUT_NOTE.format(shown=len(rows), total=len(snap.elements)))

    if not snap.elements:
        lines.append(DRAWN_CONTENT_NOTE.format(besides=""))
    elif _frame_only(snap):
        lines.append(DRAWN_CONTENT_NOTE.format(besides=FRAME_BESIDES))
    if snap.truncated:
        note = walk_stop.truncated_note(snap, response_cut=len(rows) < len(snap.elements))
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
    """
    return f"{rec.role}|{rec.subrole}|{rec.title}"


def describe_record(rec: ElementRec) -> str:
    """Short human/model-facing identity used in drift and failure messages.

    The title is clipped to :data:`DESCRIBE_TITLE_LIMIT` and kept on one line: a drift
    refusal names two records ahead of the window's tree, in the room
    :data:`RESPONSE_RESERVE` leaves, and a title is the desktop's text.
    """
    label = rec.role or "?"
    if rec.subrole:
        label += f"/{rec.subrole}"
    if rec.secure:
        return f"{label} {SECURE_PLACEHOLDER}"
    if rec.title:
        return f'{label} "{_clip(rec.title, DESCRIBE_TITLE_LIMIT)}"'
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


def _render_record(rec: ElementRec, *, text_limit: int) -> str:
    """One tree line: ``<indent><index> <role> "<title>" [<actions>] <traits> <frame>``.

    ``<actions>`` leaves out :data:`UNLISTED_ACTIONS`, and a frame that prints as
    ``0x0`` is left out.

    Field order is chosen so the two things a model needs to DECIDE come first (the
    index it will address and the label it is matching against) and the two things it
    needs to ACT come last (traits, then geometry). A model scanning for "the Save
    button" reads left-to-right and can stop at the title.
    """
    line = f"{TREE_INDENT * rec.depth}{rec.index} {rec.short_role}"
    if rec.secure:
        # THE security-critical branch. A secure record's value is never
        # rendered — and neither is its title, because a password field's title
        # is sometimes the account name it belongs to. The placeholder alone
        # tells the model an element exists and is unusable. No traits and no
        # frame either: `editable` would confirm the box accepts input, and a
        # rect locates it on screen for a coordinate click.
        return f"{line} {SECURE_PLACEHOLDER}"
    line += _named(rec, text_limit=text_limit)
    listed = [name for name in rec.actions if name not in UNLISTED_ACTIONS]
    if listed:
        line += f" [{', '.join(listed)}]"
    if not rec.enabled:
        line += " (disabled)"
    if rec.traits:
        line += f" ({', '.join(rec.traits)})"
    if rec.focused:
        # Marked inline rather than only in the trailing summary line: the summary
        # says WHICH element has focus, this says "this one" at the point the model
        # is already reading. Both, because a truncated tree may cut the summary's
        # target while still showing this line.
        line += f" {FOCUS_MARKER}"
    if rec.frame is not None and _has_size(rec.frame):
        line += " " + _render_frame(rec.frame)
    return line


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
    was requested. The code is mapped here rather than carried as text because this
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
    if not snap.image_path and cut and requested:
        return walk_stop.window_note(snap)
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


def fit_ahead(text: str) -> str:
    """*text*, the redacted lines a reply writes ahead of a tree, in :data:`AHEAD_LIMIT`.

    A launch line, an action's line with its notes, or a refusal can quote a window
    title or an app name that nothing else bounds, and the tree under it may already
    take :data:`TREE_RESPONSE_BUDGET`: a longer text would push the tree's last rows
    past the transport's cut while the cache keeps them. The middle goes, so the start
    still names the call and the end its notes and next step. Neither cut splits a
    grapheme cluster.
    """
    if len(text) <= AHEAD_LIMIT:
        return text
    half = (AHEAD_LIMIT - 1) // 2
    start = _grapheme_boundary(text, half) or half
    return f"{text[:start]}…{text[_grapheme_end(text, len(text) - half):]}"


def _clip(text: str, limit: int) -> str:
    """Collapse newlines and clip to *limit* characters with an ellipsis marker.

    Newlines are collapsed because the tree's structure IS its indentation: a
    multi-line value would otherwise forge tree lines, letting page content
    masquerade as elements the model can address.

    The cut is pulled back to a grapheme-cluster boundary so a ZWJ family,
    flag, skin-tone, keycap or accented sequence is never split (this text is
    the user's own desktop, so non-Latin is the normal case).

    A leading cluster wider than the limit has no boundary below it, so the cut
    is the limit itself: a cluster that long is hostile or malformed input, and
    emitting it whole would let it defeat the cap this function exists to
    enforce — and this text reaches the model's context unbounded, since the
    accessibility fields it clips are never bounded anywhere else.
    """
    flat = " ".join(text.split())
    if limit > 0 and len(flat) > limit:
        cut = _grapheme_boundary(flat, limit) or limit
        return flat[:cut] + "…"
    return flat


def _human_bytes(size: int) -> str:
    """``24766`` -> ``24.2 KB``."""
    if size >= _MIB:
        return f"{size / _MIB:.1f} MB"
    if size >= _KIB:
        return f"{size / _KIB:.1f} KB"
    return f"{size} B"
