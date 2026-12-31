"""Terminal-safe rendering for untrusted text.

This module is a leaf, importing the standard library and the default-ignorable table
only, so CLI, doctor, lightweight HTTP clients and the credential scanner can share one
control-sequence policy without importing each other.

The agent's steering notes are found here for the same reason: a reader of a reply sees it
without them, and the credential scanner and the channels have to agree on where one ends.
"""

from __future__ import annotations

import functools
import re
import sys
import unicodedata
from typing import NamedTuple

from kiro_crew.default_ignorable import DEFAULT_IGNORABLE_RANGES

__all__ = [
    "CONTROL_RE",
    "CONTROL_RUN_RE",
    "MARKED_CODE_RE",
    "STEER_MARKER_RE",
    "STEER_PREFIX",
    "STEER_PREFIX_RE",
    "SteerAck",
    "TERMINAL_CODE_RE",
    "balanced_close",
    "escape_hidden_characters",
    "find_steering_acks",
    "holds_control",
    "normalize_for_scanning",
    "note_spans",
    "open_steering_ack",
    "reads_as_written",
    "safe_terminal_line",
    "streamed_terminal_text",
    "strip_control_characters",
    "strip_steering_acks",
]

# Strip complete OSC and CSI sequences, other two-byte ESC sequences, and C0/C1
# controls while preserving newlines and tabs. OSC must precede the generic ESC
# alternative so its payload is removed with its introducer and terminator.
#
# The OSC payload class excludes ESC, so an OSC with no terminator stops at the next
# ESC and the search stays linear. The branch spells ESC and BEL as the characters
# themselves rather than as regex escapes, so the class reads the same to a static
# ReDoS check as it does to the regex engine.
_TERMINAL_CTRL_RE = re.compile(
    "\x1b\\][^\x07\x1b]*(?:\x07|\x1b\\\\)"  # OSC through BEL or ST
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI with the full ECMA-48 parameter class
    r"|\x1b[ -/]*[@-~]"  # other two-byte ESC sequences
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"  # C0/C1 controls (keep \n and \t)
    r"|[\ud800-\udfff]"  # lone surrogates -- see below
)

# The surrogate alternative is not decoration. A value read from the filesystem --
# ``os.readlink``, ``os.listdir`` -- is decoded with the ``surrogateescape`` error
# handler, so an undecodable byte arrives as a lone surrogate: byte ``0x9b`` becomes
# U+DC9B, not U+009B. The C1 class above matches the character and NOT the surrogate, so
# without this alternative the two spellings of one byte get opposite treatment, and the
# dangerous one is the one that survives. Both failure modes are reachable from the same
# value:
#
# * a stream opened with ``surrogateescape`` (the default under C/POSIX locale coercion,
#   so containers, systemd units and CI) encodes U+DC9B back to the raw ``0x9b``, which
#   is the 8-bit CSI -- an escape sequence this function is supposed to have removed;
# * a stream with the default ``strict`` handler raises ``UnicodeEncodeError`` on it
#   instead, so the caller crashes with a traceback where it meant to print a diagnosis.
#
# The whole surrogate range goes, not only ``U+DC80``-``U+DC9F``: the rest cannot drive a
# terminal but still cannot be encoded strictly, and a lone surrogate reaches this
# function from JSON input as well as from a file name. Stripping makes the result
# encodable by every handler, which is what "safe to print" has to mean. The cost is that
# an undecodable byte is dropped rather than shown, and it was never readable text.

#: C0 and C1 controls and DEL, minus the three kept as content.
_SCAN_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_SCAN_CONTROL_BYTES = bytes(c for c in range(0x80) if _SCAN_CONTROL_RE.match(chr(c)))

#: The invisible code points that ``unicodedata`` does NOT report as category ``Cf``.
#: Default-ignorable and rendering as nothing, so one of them splits a token exactly as a
#: zero-width space does, while a category test alone walks straight past it. Enumerated
#: because Python exposes no Default_Ignorable_Code_Point property to ask instead.
_INVISIBLE_NON_CF = frozenset(
    chr(code)
    for start, end in (
        (0x034F, 0x034F),  # combining grapheme joiner
        (0x115F, 0x1160),  # Hangul choseong and jungseong fillers
        (0x17B4, 0x17B5),  # Khmer inherent vowels
        (0x180B, 0x180D),  # Mongolian free variation selectors
        (0x180F, 0x180F),  # Mongolian free variation selector four
        (0x2065, 0x2065),  # unassigned, default ignorable
        (0x3164, 0x3164),  # Hangul filler
        (0xFE00, 0xFE0F),  # variation selectors 1 to 16
        (0xFFA0, 0xFFA0),  # halfwidth Hangul filler
        (0xFFF0, 0xFFF8),  # unassigned, default ignorable
    )
    for code in range(start, end + 1)
)

#: Plane 14's tag block, default-ignorable from end to end and tested as a range rather
#: than enumerated: 4,096 contiguous code points is a lot of single-character strings to
#: hold for a membership test an integer comparison answers. Every category appears in it
#: -- the language tag and the tag characters are ``Cf``, variation selectors 17 to 256
#: are ``Mn``, and the four reserved stretches between them are ``Cn``, which no category
#: test above recognises as invisible. A renderer draws none of them, so any one splits a
#: token as effectively as a zero-width space.
_TAG_BLOCK = range(0xE0000, 0xE1000)


def _is_invisible(character: str) -> bool:
    """Whether ``character`` renders as nothing and so can split a token unseen."""
    return (
        unicodedata.category(character) == "Cf"
        or character in _INVISIBLE_NON_CF
        or ord(character) in _TAG_BLOCK
    )


def hidden_as_markers(text: str) -> str:
    """Show each format or default-ignorable character as a ``[U+XXXX]`` marker.

    A bidi control reorders the text drawn around it and a zero-width character
    draws as nothing, so either makes the line read other than what it holds.
    """
    if text.isascii():
        return text
    marks = {ord(ch): f"[U+{ord(ch):04X}]" for ch in set(text) if _is_invisible(ch)}
    return text.translate(marks) if marks else text


def escape_hidden_characters(text: str) -> str:
    """*text* with every character that draws as nothing, or out of place, spelled out.

    Format characters (``Cf``: bidi controls, zero-width characters), line and
    paragraph separators (``Zl``/``Zp``), control characters but tab (``Cc``,
    U+0085 among them) and Default_Ignorable_Code_Points read as ``\\uXXXX``
    (``\\UXXXXXXXX`` past U+FFFF). A card shows a removed diff line this way: that
    line comes from a revision saved earlier, which never passed the card's own
    character checks, and drawn raw it could split in two or reorder.
    """

    def spelled(ch: str) -> str:
        if (
            unicodedata.category(ch) in ("Cf", "Zl", "Zp")
            or (unicodedata.category(ch) == "Cc" and ch != "\t")
            or _is_invisible(ch)
        ):
            cp = ord(ch)
            return f"\\u{cp:04X}" if cp <= 0xFFFF else f"\\U{cp:08X}"
        return ch

    return "".join(spelled(ch) for ch in text)


def _ascii_holds(value: str, unwanted: bytes) -> bool:
    """Whether ASCII *value* holds one of the *unwanted* bytes: deleting them and
    comparing lengths answers several times faster than a search does."""
    return len(value.encode("ascii").translate(None, unwanted)) != len(value)


@functools.lru_cache(maxsize=1)
def _removable_re() -> re.Pattern[str]:
    """One class of every character :func:`strip_control_characters` removes or
    :func:`_is_invisible` accepts, built once from those two, on first use."""
    points = {p for p in range(sys.maxunicode + 1) if unicodedata.category(chr(p)) == "Cf"}
    points.update(map(ord, _INVISIBLE_NON_CF), _TAG_BLOCK)
    points.update(p for p in range(0xA0) if _SCAN_CONTROL_RE.match(chr(p)))
    runs: list[list[int]] = []
    for point in sorted(points):
        if runs and runs[-1][1] == point - 1:
            runs[-1][1] = point
        else:
            runs.append([point, point])
    return re.compile("[" + "".join(f"\\U{lo:08x}-\\U{hi:08x}" for lo, hi in runs) + "]")


def reads_as_written(value: str) -> bool:
    """Whether *value* holds nothing :func:`strip_control_characters` or
    :func:`normalize_for_scanning` could remove: no control character but tab, newline
    and carriage return, and no invisible character anywhere.

    One cheap check for a caller that reads many texts and wants the walk only for
    the ones it can change. It answers False for some texts the two would hand back
    unchanged (an invisible character between two characters outside ASCII), never
    True for one they would change.
    """
    if value.isascii():
        return not _ascii_holds(value, _SCAN_CONTROL_BYTES)
    return _removable_re().search(value) is None


_TERMINAL_TEXT_MAX = 2000

# What a pattern scanner reads past. A control code is not text a reader sees, so a
# scanner that matches a pattern reads a text with its control codes taken out as well as
# the text as written, and applies every verdict to the text as written
# (``security.redaction._credential_redaction_plan``). These patterns only name the
# stretches a scan reads past, once for each kind of reader, because the readers disagree
# on which printable characters belong to a control code. The terminal's reading also
# decides what the chat prints of a streamed reply (:func:`streamed_terminal_text`), so a
# change to it changes both the redaction and what the terminal shows.
#
# Tab, newline and carriage return are content: no reading drops one, and a code ends at
# one. So does NUL, the padding of wide-encoded text, which its own pass reads
# (``platform.wide_content_is_flagged``).
_CONTROLS = r"\x01-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
_UNSEEN = _CONTROLS + "".join(f"{chr(lo)}-{chr(hi)}" for lo, hi in DEFAULT_IGNORABLE_RANGES)

#: A control character a scan reads past. A text without one gets no reading below.
CONTROL_RE = re.compile(f"[{_CONTROLS}]")
_CONTROL_BYTES = bytes(c for c in range(0x80) if CONTROL_RE.match(chr(c)))


def holds_control(value: str) -> bool:
    """Whether *value* holds a control character a scan reads past (``CONTROL_RE``).
    Every text a scan plans is asked, and most hold none."""
    if value.isascii():
        return _ascii_holds(value, _CONTROL_BYTES)
    return CONTROL_RE.search(value) is not None


#: The reading of a page: each control and invisible character dropped on its own, every
#: printable character kept.
CONTROL_RUN_RE = re.compile(f"[{_UNSEEN}]+")

# A whole control code as a terminal's parser takes it, state by state after the DEC
# VT500-series parser model (https://vt100.net/emu/dec_ansi_parser), in seven-bit and
# eight-bit form:
#
# * after an escape character, a control character is acted on and the parser goes on
#   waiting for what the escape introduces;
# * an OSC string runs to BEL or the string terminator, and a DCS, SOS, PM or APC string
#   to the string terminator;
# * a CSI sequence runs through its parameter and intermediate characters, in any order,
#   and the control characters sent inside it, to its final character;
# * any other escape runs through its intermediate characters to its final one;
# * CAN or SUB cancels any of them where it stands, and an escape or an eight-bit control
#   starts the parser over.
#
# Four things differ from that model, each on purpose. A code ends at a content
# character (tab, newline, carriage return, NUL), where the model acts on it and goes on.
# BEL ends an OSC string, as terminals in use take it. A character outside ASCII is never
# a parameter, an intermediate or a final character: it ends a CSI sequence or an escape
# and is text, where the model takes the bytes A0 to FF as 20 to 7F; in a string's
# payload it is payload like any other. And no cursor is moved: a backspace strikes out
# only the one character directly before it, and a cursor code overwrites nothing. That
# character is a printable ASCII character other than a blank: the claim stops at a
# word's end, so a struck-out blank or character outside ASCII is read as written.
#
# That is the whole claim: complete codes made of ASCII characters, and one struck-out
# ASCII character. This is no terminal emulator, and a text that only reads whole after
# more than that (a cursor moved back over it, a code a terminal ends at a character
# outside ASCII, a struck-out blank) is read as written.
#
# A branch reads a code up to what ends it; a control character that ends or cancels it
# is then read past like any other. The escape-state run is read once, before the choice
# of branch, every branch matches as far as its code runs and never fails after reading,
# and the pattern matches one code, not a run of them: no stretch is read twice and no
# repeat sits inside another.
_INSIDE = r"\x01-\x08\x0b\x0c\x0e-\x17\x19\x1c-\x1f\x7f"
_ENDS_STRING = r"\x00\t\n\r\x18\x1a\x1b\x80-\x9f"
_OSC = rf"[^\x07{_ENDS_STRING}]*"
_STRING = rf"[^{_ENDS_STRING}]*"
_CSI = rf"[ -?{_INSIDE}]*[@-~]?"

#: The reading of a terminal: each whole control code, and each printable ASCII character
#: other than a blank that a backspace strikes out, with its backspace (the ``struck``
#: group): the character printed over it is the one a terminal shows.
TERMINAL_CODE_RE = re.compile(
    rf"\x1b[{_INSIDE}]*(?:\]{_OSC}|[PX^_]{_STRING}|\[{_CSI}|[ -/{_INSIDE}]*[0-~]?)"
    rf"|\x9d{_OSC}"
    rf"|[\x90\x98\x9e\x9f]{_STRING}"
    rf"|\x9b{_CSI}"
    r"|(?P<struck>[!-~]\x08)"
    f"|[{_UNSEEN}]"
)

#: The reading of a renderer that knows only the complete seven-bit codes with a marked
#: shape (a control string through its terminator, a CSI sequence, an escape with an
#: intermediate character) and drops every other control character on its own, keeping
#: the character after it.
MARKED_CODE_RE = re.compile(
    r"\x1b[\]PX^_][^\x00-\x1f\x7f-\x9f]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[ -/]+[0-~]"
    f"|[{_UNSEEN}]"
)


def strip_control_characters(value: str) -> str:
    """Return ``value`` with the C0 and C1 control characters removed.

    A control character is terminal-escape material, not text a user wrote, so a stored
    field carries it out to no one's benefit: it drives a terminal that renders the field
    verbatim, and it splits a token for any scanner that matches a pattern. Tab, newline
    and carriage return are kept, because those three ARE content.

    This is the half of :func:`normalize_for_scanning` a caller can apply to its OUTPUT.
    The other half removes format characters, which are usually content, so a caller that
    hands a stored field back out strips controls here and keeps the format characters.
    """
    return _SCAN_CONTROL_RE.sub("", value)


def normalize_for_scanning(value: str) -> str:
    """Return ``value`` with invisible characters removed, for a text scanner.

    A scanner that decides by matching a pattern needs this. An invisible character
    embedded mid-token splits that token, so a pattern describing the token cannot
    match it, and the scanner reaches its verdict on a string no consumer displays.

    Removing invisible characters JOINS their neighbours, and that cuts both ways. It
    reveals a token split by one of them. It can also destroy a boundary a pattern
    requires: a negative lookbehind for a non-word character is satisfied by the
    invisible character itself, so joining a word character onto the token defeats the
    match that the text as stored would have produced. This is therefore NOT a
    substitute for scanning the original -- a caller that rewrites what it matches
    scans both, the text as stored and the text normalised, and applies both verdicts.

    Controls go in a FIRST pass, before any format character is judged. The judgement
    below reads a run's neighbours, and a control character is itself non-ASCII: left in
    place it would masquerade as a load-bearing neighbour and keep a format character
    sitting inside an ASCII token, which is the whole defect.

    A run of invisible characters then goes only when the characters on BOTH sides of it
    are ASCII. That is the exact condition for an ASCII token to straddle the run: a
    token is contiguous, so if one sits across the run then the character each side of it
    belongs to that token and is ASCII. Either side being non-ASCII already breaks any
    ASCII token there, so removing the run buys nothing and only risks damage -- and a
    non-ASCII side is exactly where an invisible character does work: U+200D joins the
    parts of an emoji sequence, U+FE0F selects an emoji's presentation or encloses a
    keycap, U+200C shapes Persian and Indic text, and the BIDI marks order
    mixed-direction runs such as a Latin digit before Arabic.

    A MISSING side counts as non-ASCII, so a run at either end of the string is kept: no
    token straddles a run with nothing on one side of it, and a trailing variation
    selector is ordinary content.

    :func:`kiro_crew.preview_text.drop_format_chars` drops category ``Cf``
    unconditionally and is the one implementation of that; this keeps its membership
    test rather than re-enumerating the category, adds the invisible code points that
    are not ``Cf``, and diverges only on the condition. Its own reasoning is why: it
    accepts emoji sequences decomposing because it builds a ONE-LINE PREVIEW, where
    losing a joiner costs a glyph. This normalises a stored field that goes back out in
    full and that an edit can persist, so the same loss would rewrite the user's content.

    The result holds no invisible character anywhere an ASCII token could straddle it
    unseen. Only invisible characters are removed, so no visible content is lost; a token
    split by printable text stays split, and stays split downstream too.

    Tab, newline and carriage return are kept as content. A token split by one of
    those three is therefore still split after this call.
    """
    text = strip_control_characters(value)
    # The ASCII range holds no invisible code point, so ordinary traffic skips the walk.
    if text.isascii():
        return text
    kept: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        if not _is_invisible(text[index]):
            kept.append(text[index])
            index += 1
            continue
        end = index
        while end < length and _is_invisible(text[end]):
            end += 1
        preceding = text[index - 1] if index else ""
        following = text[end] if end < length else ""
        if not (preceding and preceding.isascii() and following and following.isascii()):
            kept.append(text[index:end])
        index = end
    return "".join(kept)


def safe_terminal_line(value: str) -> str:
    """Return bounded text confined to ONE terminal line with no live controls.

    For renderers that print a prefix per line (``✅``/``⚠️``/``❌``), a newline
    in untrusted text would start an unprefixed line that reads as the CLI's own
    output. Newlines are rendered as the visible ``\\x0a`` literal (the convention
    ``doctor_deadpath`` already uses) before the length cap, so the cap applies to
    what is actually printed; tabs are kept, and carriage returns fall in the C0
    range the pattern strips.
    """
    cleaned = _TERMINAL_CTRL_RE.sub("", value).replace("\n", "\\x0a")
    if len(cleaned) > _TERMINAL_TEXT_MAX:
        return cleaned[: _TERMINAL_TEXT_MAX - 1] + "…"
    return cleaned


#: A character that starts a control code a later chunk can still finish.
_CODE_STARTS = "\x1b\x90\x98\x9b\x9d\x9e\x9f"


def _kept(code: re.Match[str]) -> str:
    """A ``TERMINAL_CODE_RE`` match as the terminal is given it: a colour code, or nothing."""
    text = code.group()
    if text.startswith("\x1b[") and text.endswith("m") and not text[2:-1].strip("0123456789;:"):
        return text
    # A lone invisible character the pattern names for scanners is text, not a code.
    return text if len(text) == 1 and not CONTROL_RE.match(text) else ""


def streamed_terminal_text(held: str, chunk: str, *, end: bool = False) -> tuple[str, str]:
    """A streamed *chunk* as the terminal is given it, and what to hold for the next one.

    A model's reply can repeat a web page, a file or a tool result, and a control code in
    it would move the cursor, redraw or scroll what is on screen, or set the window title,
    a link or the clipboard. Each whole code ``TERMINAL_CODE_RE`` reads goes (with the
    character a backspace in the same chunk strikes out), and so does every carriage
    return and NUL; tab, newline and SGR colour codes stay, so a reply without a code
    prints as written. *held* is what the call before returned to hold: a code still
    running at the end of a chunk waits for the next one (it ends at its line's end at the
    latest), and one still unfinished when *end* is set is dropped.
    """
    text, held = held + chunk, ""
    start = -1 if end else max(map(text.rfind, _CODE_STARTS))
    # A "0" goes on every code still running (as a parameter, a final character or a
    # string's payload) and on none that has ended, so only an unfinished code waits.
    code = TERMINAL_CODE_RE.match(text + "0", start) if start >= 0 else None
    if code is not None and code.end() > len(text):
        text, held = text[:start], text[start:]
    return TERMINAL_CODE_RE.sub(_kept, text).replace("\r", "").replace("\x00", ""), held


# Where the agent CLI's inline steer acknowledgement ends.
#
# The CLI folds a mid-turn steer into the turn and the model acknowledges it inline as
# ``[STEERING steer-<id>: <summary>]``. The summary is the model's own words, so it can
# hold a markdown link such as ``[PR #7](https://...)``. A frame therefore ends at the
# ``]`` that balances its own ``[``. A summary whose brackets never balance ends at the
# first ``]`` after the head, where every reader ended it before. A frame nothing closes
# is one the turn was stopped in: :func:`strip_steering_acks`, which reads finished text,
# drops it to the end of its line, and no other reader takes it for a frame.

STEER_PREFIX = "[STEERING"
# No ``\s*`` after the colon: the lazy group already admits that whitespace, and
# two quantifiers that can both take it make a failed match quadratic. The
# readers of the group strip it.
_FRAME = r"\[STEERING\s+steer-[0-9a-f-]+(?:\s*:(.*?))?\]"
#: One closed frame, matched against a whole candidate string.
STEER_MARKER_RE = re.compile(rf"^{_FRAME}$", re.IGNORECASE | re.DOTALL)
# The frame's head up to the end of its id. Nothing it matches can be a bracket,
# so a frame's own ``]`` is never inside it; what follows the id is read by hand
# in ``_summary_of`` rather than by a pattern that runs on to the ``]``.
_HEAD_RE = re.compile(r"\[STEERING\s+steer-[0-9a-f-]+", re.IGNORECASE)
STEER_PREFIX_RE = re.compile(re.escape(STEER_PREFIX), re.IGNORECASE)
_BRACKET_RE = re.compile(r"[\[\]]")
#: A head with no id yet, and the room it is looked for in.
_BARE_HEAD = ["[steering", "steer-"]
_HEAD_ROOM = 64


class SteerAck(NamedTuple):
    start: int
    #: One past the frame's closing ``]``.
    end: int
    #: The text after the colon, untrimmed; empty for a frame with none.
    summary: str


def balanced_close(text: str, start: int) -> int:
    """Index of the ``]`` that balances the ``[`` at *start*, or ``-1``."""
    depth = 0
    for bracket in _BRACKET_RE.finditer(text, start):
        depth += 1 if bracket.group() == "[" else -1
        if depth == 0:
            return bracket.start()
    return -1


def _balanced_closers(text: str) -> dict[int, int]:
    """The balancing ``]`` of every ``[`` that has one, in one pass over *text*."""
    closers: dict[int, int] = {}
    openers: list[int] = []
    for bracket in _BRACKET_RE.finditer(text):
        if bracket.group() == "[":
            openers.append(bracket.start())
        elif openers:
            closers[openers.pop()] = bracket.start()
    return closers


def find_steering_acks(text: str, *, unbalanced: bool = True) -> list[SteerAck]:
    """Every complete frame in *text*, left to right; a frame inside another is part of it.

    ``unbalanced=False`` leaves out a frame whose brackets never balance. A reader
    that acts on a frame for good while the text is still arriving passes it,
    because the first ``]`` there may close a link inside a frame whose own ``]``
    has not arrived yet.
    """
    acks: list[SteerAck] = []
    closers: dict[int, int] | None = None
    # The first "]" at or after the last head that needed one. Heads only move
    # right, so it is searched for again only once a head passes it, which keeps
    # a run of unbalanced heads linear.
    next_close = -1
    pos = 0
    # A search, not ``text.upper().find``: upper-casing can change the length
    # (``ß`` -> ``SS``), which would shift every index after it.
    while (hit := STEER_PREFIX_RE.search(text, pos)) is not None:
        start = hit.start()
        if closers is None:
            closers = _balanced_closers(text)
        close = closers.get(start, -1)
        if close < 0 and unbalanced:
            if next_close < start:
                next_close = text.find("]", start)
                if next_close < 0:
                    break
            close = next_close
        summary = _summary_of(text, start, close) if close >= 0 else None
        if summary is None:
            pos = start + 1
            continue
        acks.append(SteerAck(start, close + 1, summary))
        pos = close + 1
    return acks


def _summary_of(text: str, start: int, close: int) -> str | None:
    """The summary of the frame at ``text[start : close + 1]``, or None when it is no frame.

    The frame is ``STEER_MARKER_RE``'s grammar: the head and id, then the ``]``
    at once, or optional whitespace, a ``:`` and the summary up to the ``]``.
    """
    head = _HEAD_RE.match(text, start, close)
    if head is None:
        return None
    if head.end() == close:
        return ""
    colon = head.end()
    while colon < close and text[colon].isspace():
        colon += 1
    if colon < close and text[colon] == ":":
        return text[colon + 1 : close]
    return None


def strip_steering_acks(text: str, *, left_open: bool = True) -> str:
    """A finished *text* without its frames, the one a stopped turn left open included.

    ``left_open=False`` keeps that one, for a text that a person may have written.
    """
    out: list[str] = []
    pos = 0
    for start, end in note_spans(text, left_open=left_open):
        out.append(text[pos:start])
        pos = end
    return "".join([*out, text[pos:]])


def note_spans(text: str, *, left_open: bool = True) -> list[tuple[int, int]]:
    """Where the frames :func:`strip_steering_acks` takes out of *text* start and end."""
    spans = [(ack.start, ack.end) for ack in find_steering_acks(text)]
    after = spans[-1][1] if spans else 0
    if left_open and (cut := open_steering_ack(text[after:])) is not None:
        spans.append((after + cut[0], after + cut[1]))
    return spans


def open_steering_ack(text: str) -> tuple[int, int] | None:
    """The first frame in *text* that no ``]`` closes, to the end of its line.

    After the id only a ``:`` or the text's end may come: a shorter ``[STEER…``
    tail, or one that goes on in words, is prose.
    """
    for hit in STEER_PREFIX_RE.finditer(text, text.rfind("]") + 1):
        start = hit.start()
        head = _HEAD_RE.match(text, start)
        if head is None:
            # The text can end before the id's first character.
            if len(text) - start < _HEAD_ROOM and text[start:].lower().split() == _BARE_HEAD:
                return start, len(text)
            continue
        at = head.end()
        while at < len(text) and text[at].isspace():
            at += 1
        if at == len(text) or text[at] == ":":
            return start, next((i for i in range(at, len(text)) if text[i] in "\r\n"), len(text))
    return None
