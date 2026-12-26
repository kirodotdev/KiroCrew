"""Extract ``<mcwidget>`` spans from assistant text (Python port of the frontend parser).

This is the backend half of a two-language pair. The frontend
(``website/src/hooks/useBlockAssembler.ts`` -> ``parseBlocks``) splits a chat
message into blocks and assigns each widget block a 0-based ``widgetIndex``.
The backend auto-registers widget artifacts at message-finalize time, while both
sides derive artifact identity from ``(message_ts, widget_body)``.

So this module deliberately mirrors ``parseBlocks``'s widget detection rather
than using a simpler regex:

- Tags are matched per line, **after** inline-code spans are masked, so a
  ``<mcwidget>`` quoted in backticks while documenting the syntax is not
  extracted as a real widget.
- A fenced code block outside a widget swallows widget tags (they are literal
  code, not markup).
- A fence *inside* a widget body keeps the body opaque: a ``</mcwidget>`` inside
  that fence does not close the widget until the fence closes.
- A closing fence glued to prose (```**Summary**, ```</mcwidget>) closes the
  fence, and the glued text is read again as its own line, as ``parseBlocks``
  does with ``GLUED_CLOSE`` / ``isGluedProse``. Text that starts with an ASCII
  letter or ``_`` (```Summary) has an info string's shape and closes nothing, on
  both sides.
- A CRLF, a lone CR and an LF each end a line, and a body is joined with LF, as
  ``parseBlocks`` splits its input. Spans still index ``raw`` as written.
- An unterminated widget at end of input **is** emitted. This mirrors
  ``parseBlocks``'s ``flushWidget(!streaming)``: on final text the frontend marks
  such a widget ``complete: true`` and renders a real ``WidgetFrame`` for it (only
  a *streaming* partial gets the placeholder). Dropping it here would leave a
  rendered widget with no artifact behind it — the parity test caught exactly
  this.

Only ``streaming=False`` semantics are implemented: the backend only ever parses
final, complete message text (a streaming partial has no stable identity to
register yet).

``test/test_widget_parse.py`` and ``website/src/test/widgetSlug.test.ts`` carry
copies of the same fixture strings, kept in step by hand: no test compares the two
copies, so a parser change must update both.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List

# ── Character classes: mirror the frontend EXACTLY ──────────────────────────
#
# The frontend regexes these mirror use JS `\w` and `\s`, which are ASCII-only
# (`\w` == [A-Za-z0-9_]). Python's `\w`/`\s` are UNICODE-aware, so writing the
# visually identical pattern here makes the two parsers disagree on non-ASCII
# input, which changes which spans are registered. Body-keyed slugs prevent one
# body from binding to another, while parser parity ensures every rendered widget
# still has a registered artifact.
#
# The fence-open rule is the CommonMark one, on both sides: the info string is
# anything after the backtick run that contains no backtick, and the tag is its
# first run of non-space characters. `FENCE_OPEN` in ``useBlockAssembler.ts``
# spells it `[^`\s]*` + `[^`]*`; here JS `\s` is spelled out as ``_JS_SPACE``
# (`\s` diverges in BOTH directions — Python matches U+001C-U+001F and U+0085,
# which JS does not; JS matches U+FEFF, which Python does not). So a fence
# tagged ```例, ```error-report or ```c++ opens on both sides, and a fence line
# ending in one of those characters closes on both sides.
#
# Which lines count as a fence decides which spans are widgets. Widget slugs are
# keyed on the message timestamp plus a body fingerprint, so fence grammar
# affects only span classification. An index shift cannot rebind an artifact. A
# stored artifact with a different body is a probe miss, never a hit.
#
# Keep every class here ASCII-literal / explicit; do NOT "simplify" back to
# `\w`/`\s` — they look right and are wrong.
_ASCII_WORD = "[A-Za-z0-9_]"
#: ECMAScript `\s`, verbatim (see the note above on why Python's differs).
_JS_SPACE = (
    "[\\f\\n\\r\\t\\v\\u0020\\u00a0\\u1680\\u2000-\\u200a"
    "\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]"
)
#: One info-string tag character: not a backtick, not ECMAScript whitespace.
_FENCE_TAG_CHAR = "[^`" + _JS_SPACE[1:]

#: The exact character set JS ``String.prototype.trim`` removes. Differs from
#: Python's ``str.strip()`` in both directions — most visibly U+FEFF, which JS
#: trims and Python does not. Used for the widget body so the artifact persisted
#: by the backend is byte-identical to what the frontend renders.
_JS_TRIM_CHARS = (
    "\f\n\r\t\v\u0020"
    "\u00a0\u1680\u2000\u2001\u2002\u2003"
    "\u2004\u2005\u2006\u2007\u2008\u2009"
    "\u200a\u2028\u2029\u202f\u205f\u3000"
    "\ufeff"
)


def _js_trim(s: str) -> str:
    """Strip leading/trailing whitespace exactly as JS ``.trim()`` does."""
    return s.strip(_JS_TRIM_CHARS)


#: Open tag with its full attribute run captured, so attribute order is free.
_WIDGET_OPEN_RE = re.compile(rf'<mcwidget((?:{_JS_SPACE}+{_ASCII_WORD}+="[^"]*")*){_JS_SPACE}*>')
_WIDGET_ATTR_RE = re.compile(rf'({_ASCII_WORD}+)="([^"]*)"')
_WIDGET_CLOSE_RE = re.compile(r"</mcwidget>")
#: The line endings ``parseBlocks`` splits on: a CRLF once, a lone CR, an LF.
_LINE_END_RE = re.compile(r"\r\n|\r|\n")
#: Mirrors ``FENCE_OPEN`` in ``useBlockAssembler.ts``: leading info-string
#: whitespace is skipped, group 2 is the tag (first non-space, non-backtick
#: run), and the rest of the info string may be anything but a backtick.
_FENCE_OPEN_RE = re.compile(rf"^(`{{3,}}){_JS_SPACE}*({_FENCE_TAG_CHAR}*)[^`]*$")
#: ECMAScript ``.`` without the ``s`` flag: any character but a line terminator.
_JS_DOT = "[^\\n\\r\\u2028\\u2029]"
#: Mirrors ``GLUED_CLOSE`` in ``useBlockAssembler.ts``: a backtick run glued to
#: the text after it (```**Summary**). Group 2 is the glued text.
_GLUED_CLOSE_RE = re.compile(rf"(`{{3,}})([^`]{_JS_DOT}*)\Z")
#: Mirrors ``INFO_STRING_SHAPE``: a tag, optionally followed by whitespace or
#: ``{`` and anything, or an attribute block on its own (```{r}).
_INFO_STRING_SHAPE_RE = re.compile(
    rf"(?:[A-Za-z_][^`{{{_JS_SPACE[1:-1]}]*(?:{_JS_SPACE}{_JS_DOT}*|\{{{_JS_DOT}*)?"
    rf"|\{{{_JS_DOT}*)\Z"
)


def _is_glued_prose(rest: str) -> bool:
    """Port of ``isGluedProse``: prose glued to a closing fence, not an info string."""
    # PROSE_START is /^[\d*_#<>!~\p{L}]/u: an ASCII digit, a marker or a letter.
    # isalpha() reads Python's Unicode tables and \p{L} the browser's: a letter
    # newer than Python's tables (U+1C89 on 3.12) closes a fence only on the page.
    if "`" in rest or not rest or not (rest[0] in "0123456789*_#<>!~" or rest[0].isalpha()):
        return False
    return not _INFO_STRING_SHAPE_RE.match(rest)


#: Fence languages where a nested fence example is expected. Mirrors
#: ``NESTABLE_LANGS`` in ``useBlockAssembler.ts``.
_NESTABLE_LANGS = frozenset(
    {
        "",
        "markdown",
        "md",
        "mdx",
        "rst",
        "txt",
        "text",
        "html",
        "xml",
        "svg",
        "asciidoc",
        "adoc",
    }
)


@dataclass(frozen=True)
class ParsedWidget:
    """One complete ``<mcwidget>`` span found in a message.

    ``index`` is the 0-based ordinal among the message's widget blocks — the
    value the frontend passes as ``widgetIndex``. ``slug`` is the explicit
    ``slug=`` attribute when the agent re-emitted a known artifact, else ``""``
    (the caller derives one from ``message_ts`` + ``content``).

    ``truncated`` marks a widget whose ``</mcwidget>`` never arrived. The
    frontend still renders it on final text, so it is registered like any other,
    but the flag lets callers treat a half-written body differently if needed.
    """

    index: int
    content: str
    title: str
    slug: str
    truncated: bool = False
    #: ``(start, end)`` character offsets of the whole span in ``raw``, from
    #: ``<mcwidget`` to just past ``</mcwidget>`` (or the end of input when
    #: ``truncated``), so a reader can drop the span and keep the prose around
    #: it. Not part of a widget's identity, so equality ignores it. Backend-only:
    #: ``parseBlocks`` has no such field, and the parity above covers detection only.
    span: tuple[int, int] = field(default=(0, 0), compare=False)


def mask_inline_code(line: str) -> str:
    """Blank out balanced backtick runs (and their delimiters) in one line.

    Port of ``maskInlineCode`` in ``useBlockAssembler.ts`` with
    ``streamingTrailingLine=False``: an *unbalanced* run on a final line is
    literal text per CommonMark and is left alone. Length is preserved so match
    offsets from the masked line index correctly into the original.
    """
    out = list(line)
    i = 0
    n = len(line)
    while i < n:
        if line[i] != "`":
            i += 1
            continue
        run_start = i
        while i < n and line[i] == "`":
            i += 1
        run_len = i - run_start
        # Look ahead for a closing run of exactly the same length.
        j = i
        match_start = -1
        while j < n:
            if line[j] != "`":
                j += 1
                continue
            r2_start = j
            while j < n and line[j] == "`":
                j += 1
            if j - r2_start == run_len:
                match_start = r2_start
                break
        if match_start >= 0:
            for k in range(run_start, match_start + run_len):
                out[k] = " "
            i = match_start + run_len
        # else: unbalanced on a final line — leave as-is.
    return "".join(out)


def _parse_attrs(attr_str: str) -> tuple[str, str]:
    """Return ``(title, slug)`` from a captured attribute run."""
    title = ""
    slug = ""
    for m in _WIDGET_ATTR_RE.finditer(attr_str or ""):
        if m.group(1) == "title":
            title = m.group(2)
        elif m.group(1) == "slug":
            slug = m.group(2)
    return title, slug


def parse_widgets(raw: str) -> List[ParsedWidget]:
    """Return every widget span in ``raw``, in document order.

    Indices match the ``widgetIndex`` the frontend assigns to the same text.
    Includes a trailing unterminated widget (flagged ``truncated``) because
    ``parseBlocks`` renders one on final text — see the module docstring.
    """
    if not raw or "<mcwidget" not in raw:
        return []

    lines = _LINE_END_RE.split(raw)
    # Offset in ``raw`` of each line, so spans index the text as written.
    starts = [0] + [m.end() for m in _LINE_END_RE.finditer(raw)]
    widgets: List[ParsedWidget] = []
    state = "outside"
    widget_buf: List[str] = []
    widget_title = ""
    widget_slug = ""
    widget_fence_tick = ""
    fence_tick = ""
    fence_len = 0
    fence_nestable = False
    inner_fence_depth = 0
    # Offset in ``raw`` of the open widget's tag.
    widget_at = 0

    def flush_widget(end: int, truncated: bool = False) -> None:
        nonlocal widget_buf, widget_title, widget_slug, widget_fence_tick
        widgets.append(
            ParsedWidget(
                index=len(widgets),
                # _js_trim, not .strip(): the frontend's flushWidget uses JS
                # .trim(), whose whitespace set differs (U+FEFF et al). A
                # mismatch would persist a body that differs from what renders.
                content=_js_trim("\n".join(widget_buf)),
                title=widget_title or "Widget",
                slug=widget_slug,
                truncated=truncated,
                span=(widget_at, end),
            )
        )
        widget_buf = []
        widget_title = ""
        widget_slug = ""
        widget_fence_tick = ""

    i = 0
    reread: tuple[str, int] | None = None
    while i < len(lines) or reread is not None:
        if reread is not None:
            # A glued closing run's remainder, read again as its own line
            # (parseBlocks's ``lines[i] = glued[2]; i--``).
            line, here = reread
            reread = None
        else:
            line, here = lines[i], starts[i]
            i += 1
        if state == "outside":
            masked = mask_inline_code(line)
            w_open = _WIDGET_OPEN_RE.search(masked)
            if w_open:
                widget_title, widget_slug = _parse_attrs(w_open.group(1) or "")
                widget_at = here + w_open.start()
                after_tag = line[w_open.end() :]
                # Close tag on the same line -> single-line widget.
                w_close = _WIDGET_CLOSE_RE.search(mask_inline_code(after_tag))
                if w_close:
                    widget_buf.append(after_tag[: w_close.start()])
                    flush_widget(here + w_open.end() + w_close.end())
                else:
                    if after_tag:
                        widget_buf.append(after_tag)
                    state = "widget"
                continue
            fence = _FENCE_OPEN_RE.match(line)
            if fence:
                fence_tick = fence.group(1)
                fence_len = len(fence.group(1))
                fence_nestable = (fence.group(2) or "").lower() in _NESTABLE_LANGS
                inner_fence_depth = 0
                state = "fence"
            continue

        if state == "fence":
            if re.match(rf"^{re.escape(fence_tick)}{_JS_SPACE}*$", line):
                if inner_fence_depth > 0:
                    inner_fence_depth -= 1
                else:
                    state = "outside"
                continue
            if fence_nestable:
                inner = _FENCE_OPEN_RE.match(line)
                if inner and len(inner.group(1)) == fence_len and inner.group(2):
                    inner_fence_depth += 1
                    continue
            glued = _GLUED_CLOSE_RE.match(line)
            if (
                glued
                and inner_fence_depth == 0
                and len(glued.group(1)) >= fence_len
                and _is_glued_prose(glued.group(2))
            ):
                state = "outside"
                reread = (glued.group(2), here + len(glued.group(1)))
            continue

        if state == "widget":
            masked = mask_inline_code(line)
            w_close = _WIDGET_CLOSE_RE.search(masked)
            if w_close:
                before = line[: w_close.start()]
                if before:
                    widget_buf.append(before)
                flush_widget(here + w_close.end())
                state = "outside"
                continue
            fence = _FENCE_OPEN_RE.match(line)
            if fence:
                widget_buf.append(line)
                widget_fence_tick = fence.group(1)
                state = "widget-fence"
                continue
            widget_buf.append(line)
            continue

        if state == "widget-fence":
            if re.match(rf"^{re.escape(widget_fence_tick)}{_JS_SPACE}*$", line):
                widget_buf.append(line)
                state = "widget"
                continue
            glued = _GLUED_CLOSE_RE.match(line)
            if (
                glued
                and len(glued.group(1)) >= len(widget_fence_tick)
                and _is_glued_prose(glued.group(2))
            ):
                # Close the inner fence and read the glued text as a widget
                # line, so a </mcwidget> glued after it still ends the widget.
                widget_buf.append(glued.group(1))
                state = "widget"
                reread = (glued.group(2), here + len(glued.group(1)))
                continue
            widget_buf.append(line)
            continue

    # End of input: an open widget still flushes, matching parseBlocks's
    # flushWidget(!streaming) on final text (see module docstring). An open plain
    # fence flushes as a code block there, which is never a widget — nothing to do.
    if state in ("widget", "widget-fence"):
        flush_widget(len(raw), truncated=True)
    return widgets


#: Mirrors ``HTML_ELEMENT_RE`` in ``MarkdownRenderer.tsx``: an HTML element tag.
_HTML_ELEMENT_RE = re.compile(rf"</?[A-Za-z][A-Za-z0-9_-]*(?:{_JS_SPACE}[^<>]*)?/?>")


def is_markdown_widget_body(body: str) -> bool:
    """Port of ``isMarkdownWidgetBody`` (``MarkdownRenderer.tsx``): text and no element tag."""
    return bool(_js_trim(body)) and not _HTML_ELEMENT_RE.search(body)
