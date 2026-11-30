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

from kiro_crew.computer_use import policy
from kiro_crew.computer_use.types import (
    DEPTH_NOTE,
    FOCUS_MARKER,
    FOCUS_NOTE,
    NO_APPS_NOTE,
    SCREENSHOT_NOTE,
    SCREENSHOT_SCALE_NOTE,
    SECURE_PLACEHOLDER,
    SECURE_WINDOW_NOTE,
    SELECTION_NOTE,
    TREE_INDENT,
    TRUNCATED_NOTE,
    TRUNCATED_WINDOW_NOTE,
    UNLISTED_APPS_NOTE,
    WINDOW_ID_NOTE,
    WINDOW_ORIGIN_NOTE,
    WINDOWS_HEADER,
    AppRef,
    ElementRec,
    Snapshot,
    WindowRef,
)
from kiro_crew.imessage.plaintext import _grapheme_boundary

# Bytes-per-unit ladder for the human-readable screenshot size. Kept local: it
# is presentation, not business logic.
_KIB = 1024.0
_MIB = _KIB * _KIB

#: Per-field cap for the ``computer_list_apps`` listing. An app name, bundle id or
#: window title is one line item here, so this bounds a single hostile app from
#: crowding out the rest of the list; the flattening it comes with (see ``_clip``)
#: is what stops an embedded newline forging additional entries.
_APP_FIELD_LIMIT = 200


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
    """Render one application's on-screen windows, front to back.

    One line per window: the ``window_id`` to pass back, the title, and the screen
    rect. The rect is what tells a 66x20 helper from the real document window, so
    it is shown even though the title usually suffices. Titles are flattened and
    clipped like the app list's, and the whole listing ends with the redaction
    pass, for the same reasons.
    """
    label = _clip(app.bundle_id or app.name, _APP_FIELD_LIMIT) or "(unnamed)"
    if not windows:
        return policy.redact_result(WINDOWS_HEADER.format(count=0, app=label))
    lines = [WINDOWS_HEADER.format(count=len(windows), app=label)]
    for win in windows:
        line = f"- window_id {win.window_id}"
        title = _clip(win.title, _APP_FIELD_LIMIT)
        line += f' "{title}"' if title else " (untitled)"
        if win.bounds is not None:
            line += " " + _render_frame(win.bounds)
        lines.append(line)
    return policy.redact_result("\n".join(lines))


def render_tree(snap: Snapshot, *, text_limit: int) -> str:
    """Render one snapshot: header, indented element tree, screenshot reference.

    *text_limit* caps each individual title/value string. It is applied per
    field rather than to the whole body so a single verbose node (a text area
    holding a whole document) cannot crowd out the rest of the tree.

    Ends with the redaction pass — accessibility values are arbitrary user
    content and can contain credentials verbatim.
    """
    lines: list[str] = [f"App={snap.app.label}"]
    header = _window_header(snap, text_limit=text_limit)
    if header:
        lines.append(header)
    lines.append("")

    for rec in snap.elements:
        lines.append(_render_record(rec, text_limit=text_limit))

    if not snap.elements:
        lines.append("(no accessible elements — the window exposed an empty tree)")
    if snap.truncated:
        lines.append(TRUNCATED_NOTE.format(count=len(snap.elements)))
    if snap.depth_truncated:
        lines.append(DEPTH_NOTE.format(depth=_max_depth(snap)))
    trailer = _trailer(snap, text_limit=text_limit)
    if trailer:
        # Blank separator: these lines are ABOUT the tree, not nodes in it, and
        # without the gap the origin note reads as a sibling of the last element.
        lines.append("")
        lines.extend(trailer)

    body = policy.redact_result("\n".join(lines))

    # The image note is appended AFTER the redaction pass, deliberately. This order
    # is load-bearing: ``TestScreenshotNoteStaysOutsideRedaction`` in
    # ``test/test_computer_use_snapshot.py`` pins both cases below, and fails if
    # redaction ever stops breaking them.
    #
    # It is 100% machine-generated by this package — our own spool path
    # (``shot-<epoch-ms>-<random>.jpeg`` under ``tempfile.gettempdir()``), two
    # integer dimensions and a byte count — so it carries no user data and needs no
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
    image_note = _render_image_note(snap)
    if image_note:
        return f"{body}\n\n{image_note}"
    return body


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
    """Short human/model-facing identity used in drift and failure messages."""
    label = rec.role or "?"
    if rec.subrole:
        label += f"/{rec.subrole}"
    if rec.secure:
        return f"{label} {SECURE_PLACEHOLDER}"
    if rec.title:
        return f'{label} "{rec.title}"'
    return label


def _render_record(rec: ElementRec, *, text_limit: int) -> str:
    """One tree line: ``<indent><index> <role> "<title>" [<actions>] <traits> <frame>``.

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
    label = rec.title or rec.value
    if label:
        line += f' "{_clip(label, text_limit)}"'
    if rec.title and rec.value and rec.value != rec.title:
        # A named field's CONTENT, which the label alone would hide: an editor named
        # "Text Editor" holding typed text must show that text, or the model cannot
        # read back what it typed.
        line += f' = "{_clip(rec.value, text_limit)}"'
    if rec.actions:
        line += f" [{', '.join(rec.actions)}]"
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
    if rec.frame is not None:
        line += " " + _render_frame(rec.frame)
    return line


def _trailer(snap: Snapshot, *, text_limit: int) -> list[str]:
    """The lines that follow the tree: window origin, focus, selection.

    All three are ABOUT the tree rather than part of it, so they go after it — and
    they are returned as a list (rather than appended in place) so the ordering is
    stated in one place and testable without rendering a whole snapshot.

    Included in the redaction pass with the tree body, unlike the screenshot note:
    the selection is arbitrary user content and can contain a credential verbatim,
    which is exactly what redaction exists for.
    """
    out: list[str] = []
    if snap.app.window_id > 0:
        out.append(WINDOW_ID_NOTE.format(window_id=snap.app.window_id))
    if snap.window_bounds is not None:
        x, y, width, height = snap.window_bounds
        out.append(
            WINDOW_ORIGIN_NOTE.format(
                x=round(x), y=round(y), width=round(width), height=round(height)
            )
        )
    focused = next((rec for rec in snap.elements if rec.focused), None)
    if focused is not None:
        out.append(FOCUS_NOTE.format(index=focused.index, label=describe_record(focused)))
    if snap.selected_text:
        # Clipped and flattened like every other app-supplied string: a selection
        # can be a whole document, and its newlines would forge tree lines above.
        out.append(SELECTION_NOTE.format(text=_clip(snap.selected_text, text_limit)))
    return out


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
    """
    if snap.has_secure:
        return SECURE_WINDOW_NOTE
    if (
        not snap.image_path
        and (snap.truncated or snap.depth_truncated)
        and (snap.walk_budget is None or snap.walk_budget.want_image)
    ):
        return TRUNCATED_WINDOW_NOTE
    if not snap.image_path:
        return ""
    note = SCREENSHOT_NOTE.format(
        path=snap.image_path,
        width=snap.image_width,
        height=snap.image_height,
        size=_human_bytes(len(snap.image_jpeg)),
    )
    scale_note = _render_scale_note(snap)
    return f"{note}\n{scale_note}" if scale_note else note


def _render_scale_note(snap: Snapshot) -> str:
    """The image-pixel to screen-point conversion, or ``""`` when it is unknowable.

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
        return ""
    x, y, win_width, win_height = snap.window_bounds
    if win_width <= 0 or snap.image_width <= 0:
        return ""
    scale = snap.image_width / float(win_width)
    if scale <= 0:
        return ""
    return SCREENSHOT_SCALE_NOTE.format(
        x=round(x),
        y=round(y),
        scale=scale,
        win_width=round(win_width),
        win_height=round(win_height),
    )


def _max_depth(snap: Snapshot) -> int:
    """Deepest rendered depth — names the level the walk stopped at."""
    return max((rec.depth for rec in snap.elements), default=0)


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
