"""Local image references in text: the path grammar, and history scrubbing.

A LEAF module, for the same reason :mod:`kiro_crew.imaging` is one: two callers
need this and only one of them may import the ACP package.

* :func:`~kiro_crew.acp.prompt_blocks.build_prompt_blocks` turns a path in the
  CURRENT request into a real image block, and reads the grammar below to find
  one.
* :func:`strip_image_refs` neutralizes a reference in REPLAYED history, and is
  called from ``kiro_crew.context`` -- application code, which the
  agent-sdk-boundary gate forbids from importing ``kiro_crew.acp`` at all
  (``scripts/check_agent_sdk_boundary.py``; there is deliberately no inline
  opt-out).

Keeping one grammar for both matters more than which module hosts it: a second
copy of the pattern would drift, and then each would leave behind a path the
other reads. The two do NOT read it to the same width, and deliberately so --
the builder rewrites a candidate only after ``is_file()`` has answered, while a
substitution has no such gate, so the scrubber narrows the shapes it cannot tell
from prose (see :func:`strip_image_refs`). Where it narrows, the reference stays
in the text and the builder may still inline it off a replayed row; that is the
documented cost of not deleting the sentence around it.
``prompt_blocks`` re-exports the names it and its tests already use.

IMPORT RULE, and it is load-bearing rather than stylistic: module scope reaches
nothing that reaches ``kiro_crew.acp``. ``prompt_blocks`` imports this module at
ITS module scope, so anything imported here that leads back to the ACP package
closes a cycle -- and it closes silently, because the order that breaks is the
one where this module is FIRST into the cluster, which no test importing
``prompt_blocks`` or ``context`` ever exercises. ``kiro_crew.messaging`` is
exactly such a path: its ``__init__`` pulls ``driver`` -> ``acp.types`` ->
``acp/__init__`` -> ``acp.client`` -> ``prompt_blocks`` -> back into this module
half-built, raising ``ImportError`` on ``_PATH_RE``. So the two scanners that
live under ``kiro_crew.messaging`` are imported where they are USED, and
``test_image_refs_replay_strip`` pins a cold ``import kiro_crew.image_refs`` in a
subprocess so the rule cannot regress unnoticed. ``kiro_crew.widget_parse`` and
``kiro_crew.span_rewrite`` reach no ACP module and stay at module scope.
"""

from __future__ import annotations

import bisect
import logging
import os
import re
import tempfile
import unicodedata

from kiro_crew.span_rewrite import rewrite_spans
from kiro_crew.terminal_safe import _is_invisible
from kiro_crew.widget_parse import mask_inline_code

logger = logging.getLogger(__name__)

# Absolute paths ending in a supported raster suffix.
#
# Four properties are load-bearing:
#
# 1. The quantifier is non-greedy. A greedy `+` swallows the separator between
#    two paths, so "/tmp/a.png and /tmp/b.png" matched as ONE span ending at the
#    final ".png" -- not a file, so every image in a multi-image message was
#    dropped.
#
# 2. The character class holds HORIZONTAL whitespace only, and a lookbehind
#    forbids starting inside a URL or another path. With `\s` (which includes
#    "\n") a leading URL chained across the newline into the appended path:
#    `slack/events.py` emits "<user text>\n<image path>", so
#
#        see https://example.com/docs\n/tmp/a.png
#
#    matched as "//example.com/docs\n/tmp/a.png" -- one nonexistent path. Any
#    Slack message containing a link therefore lost its image. The `(?<![\w:/])`
#    guard rejects the "/" inside "https://" as a start position, which also
#    stops a URL that merely ends in ".png" from being probed as a local file.
#
# 3. An atomic path plus tail guards rejects longer names without swallowing a
#    separate path; a later separator across symbols marks a directory component.
#    With no later separator or image suffix, a glued non-ASCII run reads as
#    prose because nothing distinguishes it from a directory name mentioned alone.
#    Two paths glued by non-ASCII text with no space or punctuation between them
#    ("/tmp/a.png和/tmp/b.png") therefore read as ONE token: the builder inlines
#    nothing for it and the replay scrubber replaces it with one marker; a space
#    or a fullwidth comma between them keeps two pictures.
#
# 4. A later suffix in the same whitespace- and parenthesis-free run belongs
#    to this path; stopping early could attach a different picture at its prefix.
_SUFFIX_GROUP = r"(?:png|jpg|jpeg|gif|webp|bmp)"

# Bounds the path body and every lookahead scan. Space is legal inside a path,
# so without a bound a message of spaced fragments (" /a /a /a ... .png~") would
# be re-walked from every start before the tail guard refuses it; a path longer
# than this stays text.
_MAX_PATH_SCAN_CHARS = 512

# Scan through symbols so unsupported path characters cannot hide later separators.
# Punctuation ends a token: ASCII, Latin-1, General and Supplemental Punctuation,
# the arrow blocks, and the CJK/fullwidth punctuation sub-ranges. Whitespace and
# parentheses are the one deliberate overlap with the path bodies (a quoted path
# may hold them); no other break character is a path character, so letters and
# digits of every script continue a token. NUL is the scrubber's stand-in for
# masked code, so a code span ends a token too. ``+`` is a path character, not a
# break: a temp dir or a folder such as ``C++`` holds it, and it reads exactly
# like ``-``.
_TOKEN_BREAK = (
    r"\s\x00!\"#$%&'()*,:;<=>?\[\]^`{|}"
    r"\u00a1\u00a7\u00ab\u00b6\u00b7\u00bb\u00bf"
    r"\u2010-\u2027\u2030-\u205e\u2190-\u21ff\u27f0-\u27ff\u2900-\u297f"
    r"\u2e00-\u2e2e\u2e30-\u2e7f"
    r"\u3000-\u3004\u3008-\u3020\u302a-\u3030\u3037\u303d-\u303f\u30fb"
    r"\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
)
_RUN_CHARS = rf"[^{_TOKEN_BREAK}]"


def _path_marks() -> frozenset[str]:
    """Every visible combining mark (category M) that does not end a token.

    ``\\w`` matches no mark and ``re`` has no ``\\p{M}``. Visible marks exist only in
    planes 0 and 1; plane 14 holds invisible variation selectors alone.
    """
    breaks = re.compile(f"[{_TOKEN_BREAK}]")
    return frozenset(
        ch
        for ch in map(chr, range(0x20000))
        if unicodedata.category(ch)[0] == "M" and not breaks.match(ch) and not _is_invisible(ch)
    )


#: The combining marks both path bodies hold; upload names keep exactly these.
PATH_MARKS = _path_marks()
_MARKS = "".join(sorted(PATH_MARKS))

#: Space and tab only -- NEVER `\s`. See note 2 above.
_PATH_CHARS = rf"[\w{_MARKS}./@~+ \t()\-]"

#: A path begins at the text start or after a token break, never mid-token:
#: rules out "https://host/...", a "/" already inside a longer path, and the
#: second of two paths glued by a symbol -- which would otherwise be inlined
#: alone while the first is dropped without a word.
_NOT_MID_TOKEN = rf"(?<![\w:/])(?<![^{_TOKEN_BREAK}])"
#: A longer name begins where a word character follows the suffix, directly or
#: after a joiner. A period before a CAPITAL letter is the one exception: file
#: extensions are lowercase and sentences start upper, so `/tmp/a.png.Then`
#: is a picture followed by prose, while `/tmp/a.png.backup` is another file
#: (the class opts out of the pattern's IGNORECASE so the case still counts).
_NOT_LONGER_NAME = (
    rf"(?![A-Za-z0-9_~]|[/@+\-][A-Za-z0-9_]|(?-i:\.[a-z0-9_])"
    rf"|{_RUN_CHARS}{{0,{_MAX_PATH_SCAN_CHARS}}}?/)"
)
_NO_LATER_SUFFIX = rf"(?!{_RUN_CHARS}{{0,{_MAX_PATH_SCAN_CHARS}}}?\.{_SUFFIX_GROUP})"

_POSIX_PATH_RE = re.compile(
    rf"{_NOT_MID_TOKEN}((?>/{_PATH_CHARS}{{1,{_MAX_PATH_SCAN_CHARS}}}?"
    rf"\.{_SUFFIX_GROUP}{_NO_LATER_SUFFIX}))"
    rf"{_NOT_LONGER_NAME}",
    re.IGNORECASE,
)

# Windows absolute paths: a drive letter ("C:\...", "C:/...") or a UNC share
# ("\\\\host\\share\\..."). Temp attachments land in %LOCALAPPDATA%\Temp and
# dashboard uploads in %USERPROFILE%\.kiro\crew\uploads, so on Windows the
# POSIX grammar matched NOTHING and every image stayed prose -- then the temp
# file was deleted at end of turn, leaving a dead reference.
#
# Platform-gated rather than merged into one pattern: backslash and ":" are
# legal in POSIX filenames, so accepting Windows shapes everywhere makes prose
# like `the path C:\docs\logo.png is an example` a candidate -- and on Linux a
# file with that literal name can exist in the CWD, which would inline a file
# the user only mentioned. Matching the host's own grammar keeps that impossible.
#
# The UNC alternative accepts both separators after the leading pair
# (``\\host\share\...`` and ``//host/share/...``): the dashboard composer
# serializes image attachments with forward slashes (a markdown destination
# cannot carry raw backslashes -- CommonMark eats ``\`` before punctuation),
# and Windows file APIs accept the forward-slash form verbatim. The leading
# pair likewise accepts ``//``; ``(?<![\w:/])`` guards it from matching inside
# a URL's ``://``.
# ``~`` is load-bearing on Windows and was the bug this class was missing: a
# runner's ``%TEMP%`` resolves to the 8.3 SHORT name of its profile
# (``C:\Users\RUNNER~1\AppData\Local\Temp\...`` on GitHub Actions), and a user
# can equally be ``Admini~1``. Without the tilde the non-greedy ``+?`` could not
# cross it, so the whole path failed to match and every Windows attachment under
# such a temp dir stayed prose -- then its temp file was swept at end of turn,
# leaving a dead reference. The POSIX class has always held ``~``; this keeps the
# two grammars symmetric on the one character a real Windows temp path needs.
_WINDOWS_PATH_CHARS = rf"[\w{_MARKS}\\/.@~+ \t()\-]"
# A drive colon glued into a token continues it: without this the colon ends
# the run and a second absolute path glued on by prose hides from both guards,
# so the first picture is attached alone where the POSIX grammar attaches none.
# Only a letter GLUED to the token counts -- preceded by a character that neither
# ends a token nor spells a word: after whitespace the drive begins its own path,
# and "https:" is a scheme, not a drive, so neither can carry a body from a
# non-image path through prose into a later picture.
_WINDOWS_DRIVE_COLON = rf"(?<=[^{_TOKEN_BREAK}A-Za-z0-9_][A-Za-z]):(?=[\\/])"
_WINDOWS_RUN_CHARS = rf"(?:{_WINDOWS_DRIVE_COLON}|{_RUN_CHARS})"
_WINDOWS_PATH_BODY = rf"(?:{_WINDOWS_DRIVE_COLON}|{_WINDOWS_PATH_CHARS})"
_WINDOWS_NOT_LONGER_NAME = (
    rf"(?![A-Za-z0-9_~]|[\\/@+\-][A-Za-z0-9_]|(?-i:\.[a-z0-9_])"
    rf"|{_WINDOWS_RUN_CHARS}{{0,{_MAX_PATH_SCAN_CHARS}}}?[\\/])"
)
_WINDOWS_NO_LATER_SUFFIX = (
    rf"(?!{_WINDOWS_RUN_CHARS}{{0,{_MAX_PATH_SCAN_CHARS}}}?\.{_SUFFIX_GROUP})"
)
_WINDOWS_PATH_RE = re.compile(
    rf"(?<![\w:])(?:(?<![\w:/]))(?<![^{_TOKEN_BREAK}])((?>(?:[A-Za-z]:[\\/]"
    rf"|[\\/]{{2}}[^\\/:*?\"<>|\r\n]{{1,{_MAX_PATH_SCAN_CHARS}}}[\\/])"
    rf"{_WINDOWS_PATH_BODY}{{1,{_MAX_PATH_SCAN_CHARS}}}?\.{_SUFFIX_GROUP}"
    rf"{_WINDOWS_NO_LATER_SUFFIX}))"
    rf"{_WINDOWS_NOT_LONGER_NAME}",
    re.IGNORECASE,
)

_PATH_RE = _WINDOWS_PATH_RE if os.name == "nt" else _POSIX_PATH_RE


#: Stands in for a local image reference in text that is NOT the current turn.
#:
#: It deliberately carries neither the path nor the alt text.
#:
#: The path is the harmful half twice over. When the file is still readable,
#: ``build_prompt_blocks`` re-inlines it -- so a picture an earlier compaction
#: already dropped comes back at full byte cost, on this turn and on every later
#: cold start, and the surrounding markdown is left mangled into
#: ``![alt]([image: name])`` because the substitution rewrites the destination
#: inside the link. When the file is absent -- a swept temp upload, a pruned
#: attachment, a sensitive-path refusal, an oversize or an undecodable file,
#: which are five separate skip branches in that builder -- no image block is
#: emitted at all and the path is left in the text verbatim.
#:
#: The alt text goes too, because a caption is indistinguishable from a
#: description: a model handed ``![the login error](...)`` with no picture has
#: prose asserting what the picture showed, which is the behaviour being fixed.
#:
#: Distinct from ``[image: <name>]``, which ``build_prompt_blocks`` writes to
#: mean the OPPOSITE -- that the picture is attached to this very request.
STRIPPED_IMAGE_MARKER = "[image not carried into this context]"

#: Cheap "could either grammar match at all" pre-test. Every row of every
#: history build pays this, so the two real scans below must not run unless a
#: raster suffix is present somewhere in the row.
_ANY_IMAGE_SUFFIX_RE = re.compile(rf"\.{_SUFFIX_GROUP}", re.IGNORECASE)

#: A bare attachment path STANDS ALONE: it opens the row, or follows whitespace
#: or an opening delimiter. ``_PATH_RE``'s own ``(?<![\w:/])`` guard only
#: forbids starting mid-token, which still admits a path embedded in a URL
#: query -- ``?src=/tmp/a.png`` is preceded by ``=``, which that guard permits.
#:
#: ``build_prompt_blocks`` can afford the looser guard because its rewrite is
#: CONDITIONAL: it edits the text only after it has actually read a file, so an
#: unreadable URL-embedded path is left exactly as written. A substitution has
#: no such condition, and rewriting the inside of a URL is corruption rather
#: than scrubbing. The consequence is stated in :func:`strip_image_refs`.
#:
#: The opening delimiters are shared with :data:`_OPENERS_RE` so the two cannot
#: drift into a delimiter one of them treats as prose and the other as syntax.
_OPENING_DELIMS = r"(\[<\"'"
_STANDALONE_LEAD_RE = re.compile(rf"[\s{_OPENING_DELIMS}]")

#: What may precede a path that is still ALONE on its line: indentation, the
#: list, task-list and quote markers a reply sets a file list in, and Slack's
#: own bullet. A marker with no space after it is still rejected, one step
#: earlier, by :data:`_STANDALONE_LEAD_RE`: a path must follow whitespace or an
#: opening delimiter, and that guard is base behaviour this pass does not widen.
_LINE_LEAD_RE = re.compile(r"[ \t]*(?:(?:[-*+\u2022]|\d{1,9}[.)])[ \t]+|>[ \t]*|\[[ xX]\][ \t]+)*")

#: What may FOLLOW it and still leave it alone on its line: sentence
#: punctuation, then blanks. A word after it means the line is prose.
_LINE_TAIL_RE = re.compile(r"[.,;:!?]*[ \t\r]*")

#: The file name a channel's attachment writer mints, which is what lets a span
#: alone on its line vouch for itself. Every channel ingests through
#: ``messaging.attachments._make_temp`` -- a bare ``tempfile.mkstemp``: the
#: default prefix, eight characters of ``[a-z0-9_]``, and the image suffix
#: (kept, or replaced by the sniffed type's) -- and appends the result on its
#: own line. That name holds no whitespace, so a channel path carries a space
#: only where its temp DIRECTORY does (a Windows profile named ``John Smith``).
#: Being alone on a line is not enough by itself: ``/var/log/app has the broken
#: logo.png.`` is a whole line a person types, and it ends in a word, not in
#: this name.
_CHANNEL_ATTACHMENT_NAME_RE = re.compile(
    rf"{re.escape(tempfile.gettempprefix())}[a-z0-9_]{{8}}\.{_SUFFIX_GROUP}",
    re.IGNORECASE,
)

#: A markdown link destination in ANGLE form, which is how CommonMark spells a
#: destination holding a space -- and the only delimiter shape that vouches for
#: a spaced span. The bare ``](a b)`` form does not: this repo's own reader ends
#: such a destination at the first space (``outbound_files.md_destination``), so
#: the span is not one path to the code that consumes it. Nor does a quote pair:
#: ``"/var/log/app has the broken logo.png"`` is one sentence a person types, so
#: reading quotes as proof of a single path deletes it -- the defect this pass
#: exists to stop, not a shape to trade for coverage.
_LINK_DEST_OPEN = "](<"
_LINK_DEST_CLOSE = ">)"

#: The delimiters a path can be written inside, which therefore sit between a
#: span's last whitespace and the path itself rather than being part of it.
_OPENERS_RE = re.compile(rf"[{_OPENING_DELIMS}]*")


def _spaced_span_is_one_path(
    text: str, start: int, end: int, line_starts: list[int], lead_ends: dict[int, int]
) -> bool:
    """Whether *text*[start:end], which holds a space or tab, is ONE path by its shape.

    ``_PATH_CHARS`` admits horizontal whitespace because a real attachment name
    can carry it (``Screen Shot 2024.png``), and the builder can afford that
    because it inlines a candidate only once ``is_file()`` has said yes. Read
    with no such gate, the class turns prose into a path: in ``check
    /var/log/app and tell me why logo.png is broken`` it spans from ``/var`` to
    ``.png``. So the shape alone vouches for a spaced span only where nothing
    else can be meant: it is what a channel appends -- alone on its line AND
    ending in the name the channel writer mints
    (:data:`_CHANNEL_ATTACHMENT_NAME_RE`) -- or it is a markdown link's
    angle-form destination, which holds nothing but a path.

    *line_starts* is every line's start offset, so both line bounds come from a
    bisection rather than a scan over a long single-line row. *lead_ends* caches,
    per line index, where the line's greedy :data:`_LINE_LEAD_RE` match ends:
    the lead check is a ``fullmatch`` from the line's start, so without the
    cache every candidate on a line re-reads that line's lead -- quadratic on a
    row with a long lead and many spaced spans. A lead that ends BEFORE *start*
    cannot fullmatch up to it (the greedy match is the longest the grammar
    admits from that line start, and every shorter match ends at or before it),
    so that one comparison settles every candidate but the one the lead
    actually reaches.
    """
    after = bisect.bisect_right(line_starts, start)
    line_start = line_starts[after - 1]
    # The next line's start, minus its newline -- never a forward scan, which on
    # a long single-line row costs as much as the whole strip.
    line_end = line_starts[after] - 1 if after < len(line_starts) else len(text)
    # The name first: it is the narrowest test, and prose fails it.
    name_start = max(text.rfind("/", start, end), text.rfind("\\", start, end)) + 1
    if _CHANNEL_ATTACHMENT_NAME_RE.fullmatch(text, name_start, end):
        lead_end = lead_ends.get(after)
        if lead_end is None:
            lead = _LINE_LEAD_RE.match(text, line_start)
            # The lead grammar admits the empty string, so the match never misses.
            lead_end = lead_ends[after] = lead.end() if lead is not None else line_start
        if (
            start <= lead_end
            and _LINE_LEAD_RE.fullmatch(text, line_start, start)
            and _LINE_TAIL_RE.fullmatch(text, end, line_end)
        ):
            return True
    return (
        text[start - len(_LINK_DEST_OPEN) : start] == _LINK_DEST_OPEN
        and text[end : end + len(_LINK_DEST_CLOSE)] == _LINK_DEST_CLOSE
    )


#: Stands in for a masked character. Outside ``_PATH_CHARS`` and
#: ``_WINDOWS_PATH_CHARS`` and inside ``_TOKEN_BREAK``, so it ends a candidate
#: and the run after one, does not start one, and does not stop the path right
#: after it from starting one.
#: The one place it can still sit INSIDE a candidate is the UNC host segment of
#: ``_WINDOWS_PATH_RE``, a negated class that admits it -- as it admitted the
#: space the mask wrote before -- so a code span inside a ``\\host\share``
#: prefix is not a boundary on Windows.
_MASKED = "\x00"


def _mask_code_spans(text: str, iter_fence_spans) -> str:
    """*text* with fenced blocks and inline code blanked, length preserved.

    Offsets from a scan of the result therefore index straight into *text*.
    Newlines are kept so the per-line inline pass still sees the real line
    structure. Both span rules are borrowed rather than re-spelled --
    ``iter_fence_spans`` is the whole-text view of the splitter's own fence
    machine, and ``mask_inline_code`` is the shared port of the frontend's
    balanced-backtick rule -- because a second spelling of either diverges on
    the next CommonMark fix.

    The fence scanner arrives as an argument because it cannot be imported at
    this module's scope (see the IMPORT RULE) and its caller already pays that
    deferred import once per call.
    """
    chars = list(text)
    for start, end in iter_fence_spans(text):
        for i in range(start, end):
            if chars[i] != "\n":
                chars[i] = _MASKED
    fenced = "".join(chars)
    if "`" not in fenced:
        # Only a backtick run can make the inline pass change a character, and
        # the fence pass already wrote the sentinel, so there is nothing to
        # remap -- which is the common row, on a path that runs per history row.
        return fenced
    masked = "\n".join(mask_inline_code(line) for line in fenced.split("\n"))
    # ``mask_inline_code`` is the shared port and blanks with a SPACE, which
    # ``_PATH_CHARS`` admits -- so a candidate would run straight through a code
    # span and out the other side. Every character the mask changed becomes the
    # sentinel instead, which no path class holds, so code ends a candidate here
    # the way a backtick ends one for the builder.
    return "".join(_MASKED if m != o and m == " " else m for m, o in zip(masked, text, strict=True))


_LINE_RE = re.compile(r"[^\n]+")


def mask_literal_spans(text: str, *, first_line_indent_is_code: bool = True) -> str:
    """*text* with every span written as literal text masked, length preserved.

    A literal span is one a reader takes as text ABOUT a path rather than a
    reference to a picture: a closed fenced block and inline code
    (:func:`_mask_code_spans`), a four-column-indented line that is not a list
    item's content (indented code), and escaped ``\\![x](...)`` markup. The last
    two are judged by the same predicate
    :func:`~kiro_crew.messaging.outbound_files.iter_local_refs` uses for a
    markdown marker. Every masked character becomes :data:`_MASKED`,
    which no path class holds, and newlines are kept, so offsets from a scan of
    the result index straight into *text*.

    Both :func:`~kiro_crew.acp.prompt_blocks.build_prompt_blocks` and
    :func:`strip_image_refs` scan ``_PATH_RE`` over this view, so literal text
    the scrubber keeps in a history row is text the builder attaches nothing
    from when that row is replayed. Reads no files.

    ``first_line_indent_is_code=False`` reads an indent on the first line as
    prose, for an indented line and an image marker alike. The history scrubber
    needs that: replay puts a role label in front of a row's first line, so its
    indent is gone by the time the builder reads it, and a path the scrubber
    kept there would be attached again.

    A fence that never closes is NOT masked. A channel appends its attachment
    paths as bare lines after the user's text (``append_attachment_context``),
    so a dangling opener the user typed would otherwise turn the real
    attachments that follow it into code. Reading it as prose on both sides
    keeps the agreement above. The channel also closes such a fence before the
    paths (:func:`~kiro_crew.messaging.split.close_open_fence`), so a delimiter
    line in an attached file's body cannot close it after them.
    """
    # Deferred: see this module's IMPORT RULE.
    from kiro_crew.messaging.literal_markers import is_code_indent, list_content_lines
    from kiro_crew.messaging.outbound_files import _MarkerReader, iter_image_destinations
    from kiro_crew.messaging.split import iter_fence_spans

    fenced = list(iter_fence_spans(text))
    if fenced and fenced[-1][1] == len(text):
        # A fence that closes on the last line also ends at len(text). Probe
        # with one more line: a closed fence still ends where it did (plus the
        # newline its closer now carries), an open one runs on into the probe.
        probe = list(iter_fence_spans(text + "\n" + _MASKED))
        if probe and probe[-1][1] == len(text) + 2:
            fenced.pop()
    masked = _mask_code_spans(text, lambda _text: fenced)
    listed = list_content_lines(text) if "\n " in text or "\n\t" in text else frozenset()
    spans: list[tuple[int, int]] = [
        m.span()
        for m in _LINE_RE.finditer(text)
        if (first_line_indent_is_code or m.start() > 0)
        and is_code_indent(text[m.start() : m.start() + 4])
        and m.start() not in listed
    ]
    if "![" in text:
        reader = _MarkerReader(text, fenced)
        for match, dest, consumed in iter_image_destinations(text):
            if dest and reader.literal(
                match.start, first_line_indent_is_code=first_line_indent_is_code
            ):
                spans.append((match.start, match.end + consumed))
    if not spans:
        return masked
    chars = list(masked)
    for start, end in spans:
        for i in range(start, end):
            if chars[i] != "\n":
                chars[i] = _MASKED
    return "".join(chars)


def mask_user_literal_text(message: str) -> str:
    """*message* with literal text masked in each user segment, judged alone.

    Every :data:`~kiro_crew.prompt_segments.SOURCE_USER` segment goes through
    :func:`mask_literal_spans` on its own, so no fence
    pairs across a segment boundary: injected text that ends inside a fence it
    never closes (a cancelled turn's partial answer, a Slack thread root) cannot
    turn the user's picture into code. Injected segments are kept as written;
    nothing in them is upgraded anyway. A plain string is one user segment and
    is judged whole. Length is preserved, so offsets index straight into
    *message*.

    The one view both :func:`~kiro_crew.acp.prompt_blocks.build_prompt_blocks`
    and the unsupported-image recovery scan, so the two cannot disagree about
    which path is a reference. ``prompt_segments`` is imported here, where it
    is used, per this module's import rule.
    """
    from kiro_crew.prompt_segments import SOURCE_USER, segments_of

    pieces: list[str] = []
    pos = 0
    for source, segment in segments_of(message):
        if source == SOURCE_USER:
            # A segment that starts mid-line has lost that line's indent to the
            # text in front of it, so its first line reads as prose.
            starts_line = pos == 0 or message[pos - 1] == "\n"
            segment = mask_literal_spans(segment, first_line_indent_is_code=starts_line)
        pieces.append(segment)
        pos += len(segment)
    return "".join(pieces)


def last_token_path_start(text: str, start: int, end: int) -> int | None:
    """Where the span *text*[start:end]'s last token starts, when that token is a path.

    The grammar admits a space or tab inside a path (``Screen Shot 2024.png``), so a
    span can run from a path-like word in prose to a picture: "check /var/log and
    /tmp/a.png" spans both. When the span's last token is a path on its own, THAT is
    the reference. It has to be the whole token, bar an opening delimiter the token
    is written inside ("why (/tmp/a.png) is broken"); a match further in is only the
    tail of a longer name ("photos (1)/img.png" matches from "/img.png"). Any
    sub-match ends where the span does: the grammar is non-greedy, so the span's own
    suffix is the only one it holds.

    Both readers of a spaced span apply this one rule: the replay scrubber, which
    has no file to ask, replaces this token rather than the span, and the prompt
    builder reads it when the whole span is not a file it may read. None when the
    span holds no space or tab, or its last token is not a path on its own.
    """
    spaced = max(text.rfind(" ", start, end), text.rfind("\t", start, end)) + 1
    if not spaced:
        return None
    last = _PATH_RE.search(text, spaced, end)
    if last is None or not _OPENERS_RE.fullmatch(text, spaced, last.start(1)):
        return None
    return last.start(1)


def _bare_path_spans(text: str) -> list[tuple[int, int]]:
    """Spans of *text* holding a standalone local image path, in order."""
    # Deferred: see this module's IMPORT RULE. kiro_crew.messaging.__init__
    # reaches kiro_crew.acp.types, and prompt_blocks imports this module at its
    # own module scope, so importing it above would close that cycle.
    from kiro_crew.messaging.outbound_files import is_remote_destination

    try:
        # A replayed row is framed with a role label in front of its first line
        # (``replay_text``: ``f"{role}: {content}"``), which takes that line's
        # indent away, so the builder reads it as prose. Only the first line
        # loses its indent; every later line keeps it.
        masked = mask_literal_spans(text, first_line_indent_is_code=False)
    except Exception:  # pragma: no cover - defensive: a scan must never break a turn
        logger.debug("image refs: literal-span mask failed", exc_info=True)
        return []
    spans: list[tuple[int, int]] = []
    line_starts: list[int] | None = None
    # Per line index, where that line's greedy lead match ends: filled on the
    # first spaced candidate a line holds and read by every later one, so a
    # long lead is scanned once per line rather than once per candidate.
    lead_ends: dict[int, int] = {}
    for match in _PATH_RE.finditer(masked):
        start, end = match.span(1)
        spaced = max(masked.rfind(" ", start, end), masked.rfind("\t", start, end)) + 1
        if spaced:
            # The span's last token can be a path on its own, and then THAT is
            # the reference (see last_token_path_start); otherwise the full span
            # stays the candidate.
            last = last_token_path_start(masked, start, end)
            if last is not None:
                start, spaced = last, 0
        if start > 0 and not _STANDALONE_LEAD_RE.match(text[start - 1]):
            continue
        raw = text[start:end]
        # A protocol-relative URL ("//cdn/x.png") is a path shape to both
        # grammars -- `_POSIX_PATH_RE` because it opens with "/", and
        # `_WINDOWS_PATH_RE` because "//" also spells a UNC share. Whether a
        # given "//" destination is remote is exactly the question
        # `is_remote_destination` exists to answer (a roaming profile's own
        # UNC attachment is local; an arbitrary share or URL is not), and
        # `iter_local_refs` already answers it through that predicate. Calling
        # the SAME predicate here makes the two passes agree by construction
        # rather than by coincidence, which is what the "remote references are
        # left alone" contract above actually requires -- testing the
        # `REMOTE_PREFIXES` tuple directly is the bug its own docstring warns
        # against, reading a stored UNC attachment as a remote URL. The
        # directions still match the builder's: a destination the predicate
        # calls remote is left in place (nothing answers `is_file()` for it),
        # and one it calls local is stripped here exactly as the builder would
        # inline it out of the current turn.
        if is_remote_destination(raw):
            continue
        if not spaced:
            spans.append((start, end))
            continue
        if line_starts is None:
            line_starts = [0, *(m.end() for m in re.finditer("\n", text))]
        # Whitespace with no shape to vouch for it: prose keeps every word.
        if _spaced_span_is_one_path(text, start, end, line_starts, lead_ends):
            spans.append((start, end))
    return spans


def strip_image_refs(text: str) -> str:
    """*text* with every local image reference replaced by a content-free marker.

    The inverse of :func:`~kiro_crew.acp.prompt_blocks.build_prompt_blocks`, for
    text that is replayed or recalled HISTORY rather than the current request: a
    history row names a picture that belonged to an earlier turn, and the two
    ways that reference can be read are both wrong (see
    :data:`STRIPPED_IMAGE_MARKER`). Replacing it with a marker is the "fully
    removed" half of the only two honest options, since a text vehicle cannot
    carry bytes.

    Both shapes a row can hold are covered, in the order that keeps them from
    overlapping: markdown ``![alt](dest)`` first, via the same
    :func:`~kiro_crew.messaging.outbound_files.iter_local_refs` scan the
    attachment store uses -- which is what the dashboard persists -- and then
    bare paths, which is what a Slack or Telegram inbound message appends.
    Doing markdown first means the second pass never sees a destination that
    was already inside a link. That scan also reports a reference written
    inside another's title, and :func:`~kiro_crew.span_rewrite.rewrite_spans`
    joins the overlapping spans, so the outer markup, title included, becomes
    one marker.

    The bare-path pass is ``_PATH_RE`` -- the same pattern the builder reads, so
    the two cannot drift into a path this function leaves behind for that one to
    pick up -- read over the same view and narrowed by one condition the builder
    does not need, because its rewrite happens only after a file was actually
    read while a substitution has no such condition:

    * literal text is masked (:func:`mask_literal_spans`), so a fenced,
      inline-code, 4-space-indented or escaped ``\\![x](...)`` path is
      documentation and stays readable -- the builder scans the same view, so
      it attaches none of these either;
    * the path must stand alone (:data:`_STANDALONE_LEAD_RE`), so a path inside
      a URL query is left as part of its URL.

    Rewriting either is corruption, which is strictly worse than the residue of
    not rewriting it: a URL-embedded path naming a file that still exists can
    still be inlined out of a replayed row, exactly as it would be out of the
    current turn's text without this function. Narrowing here does not change
    that behaviour in either direction.

    One more shape is read conservatively, because the grammar cannot settle it
    and the scrubber has no file to ask. A span holding a space or tab may be a
    spaced file name (``Screen Shot 2024.png``) or a stretch of prose (``check
    /var/log/app and tell me why logo.png is broken``). Its last token is tried
    as a path on its own first, and otherwise its shape has to vouch for it
    (:func:`_spaced_span_is_one_path`: a channel's own attachment line, or a
    markdown link's angle-form destination). The residue is every other spaced
    path -- a ``Screen Shot 2024.png`` a person typed, even alone on its line --
    which keeps its text: settling it needs either a filesystem probe -- a
    blocking call on the event loop, and the data home behind it can be a
    network share -- or a guess at the span's interior, whose own failure mode
    is deleting the prose this function exists to keep.

    Remote and ``data:`` references are left alone, matching
    ``iter_local_refs``: neither is a local path, so neither is inlined and a
    URL stays usable to a tool-capable agent. That agreement is enforced rather
    than assumed -- the bare-path pass calls the same ``is_remote_destination``
    predicate, because a protocol-relative ``//cdn/x.png`` is a path shape to
    BOTH grammars and only the predicate can tell a genuine URL from a stored
    UNC attachment on a roaming profile's share.

    One residue remains, inherited. ``_PATH_RE`` is platform-gated, so a bare
    Windows path in a transcript transferred to a POSIX host is not matched --
    it is not inlined there either, and the markdown shape is matched on both
    hosts -- and on either host the builder reads the same gated grammar, so a
    shape this pass leaves is one the builder finds only when the file is still
    there.

    NOT for a caller with its own image handling. ``chat_title._title_text``
    keeps an ESCAPED or code-quoted ``![x](...)`` readable in a title prompt
    (``test_prompt_preserves_escaped_and_code_quoted_markdown_images``) and
    strips image references its own way, so it does not call this.

    Reads no files and mutates nothing: it returns a new string. Every rule
    above is lexical, so a history build makes no filesystem call at all. That
    matters because this runs inline on the event loop, while the builder's
    own probes are deliberately offloaded (``acp.client`` runs it through
    ``asyncio.to_thread``): resolving the data home here would put a
    ``Path.resolve()`` on a user-set ``KIROCREW_HOME`` -- a network share on a
    roaming profile -- in front of every history row.
    """
    if not isinstance(text, str) or not text or not _ANY_IMAGE_SUFFIX_RE.search(text):
        return text
    # Deferred for the same reason as in _mask_code_spans: see the IMPORT RULE.
    from kiro_crew.messaging.outbound_files import iter_local_refs

    out = text
    try:
        refs = iter_local_refs(out)
    except Exception:  # pragma: no cover - defensive: a scan must never break a turn
        logger.debug("image refs: reference scan failed", exc_info=True)
        refs = []
    out = rewrite_spans(out, [(ref.start, ref.end, STRIPPED_IMAGE_MARKER) for ref in refs])
    return rewrite_spans(
        out, [(start, end, STRIPPED_IMAGE_MARKER) for start, end in _bare_path_spans(out)]
    )
