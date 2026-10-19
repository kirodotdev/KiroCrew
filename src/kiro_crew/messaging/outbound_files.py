"""Channel-neutral extraction of local file references from an outbound reply.

An agent that produces an image writes it into the reply as markdown --
``![chart](/tmp/chart.png)``. The dashboard renders that inline, but a chat
channel does not: Discord and Telegram deliver the raw text, so the user reads a
filesystem path where the picture should be. Sending the file natively means
pulling those references OUT of the text and handing the transport a list of
files to upload alongside the remaining prose.

This module owns the part that is identical for every channel: find the local
references, decide which are safe to send, rewrite the text without them, and
report the rest. What it deliberately does NOT own is the upload -- every
transport has its own multipart shape, its own per-file size ceiling and its own
count limit, so the channel keeps that half.

**Extract before splitting.** A reply is chunked to a channel's message-length
limit downstream (:mod:`kiro_crew.messaging.split`). Extraction has to run
first: after splitting, one ``![alt](path)`` can straddle two chunks, and a cut
inside the markup leaves half a link in each -- unrecognisable to any later pass
and visible to the user as broken markdown. Running first also shrinks the text
that has to be split, which can remove a cut entirely.

**A reference inside a code fence is documentation, not a picture to send**, and
which offsets are fenced comes from :func:`kiro_crew.messaging.split.iter_fence_spans`
-- the same state machine the splitter runs, exposed as a whole-text view. Nothing
about the fence grammar is re-derived here, because a second spelling of "which
run length closes which fence character" diverges on the next CommonMark fix.

**Rejections are returned, never swallowed.** Mirrors
:mod:`kiro_crew.messaging.attachments` on the inbound side: silently dropping a
file is the defect, because the user is left reading a reply that references a
picture with no picture and no explanation. Callers surface
:attr:`ExtractResult.rejections`; text whose file was rejected keeps its original
markup, so the path stays visible in the message. Each rejection carries a
machine-readable reason code alongside its default prose, so a channel can
re-word or branch without parsing English.

**The bytes travel, not the path.** :attr:`OutboundFile.data` holds the content
every gate below was applied to, and a transport uploads exactly that. A path
handed onward would be resolved a second time at upload, and anything able to
write that directory in between -- another turn, a subagent, a cron -- could swap
what gets sent for something no gate here ever saw.

**Security floor.** Every reference clears the same gates before it can become an
upload, and each one exists because the reply text is not trustworthy input -- a
prompt-injected agent chooses what it writes:

* a containment check against the approved roots (:func:`approved_roots`):
  the provider's working directory the channel authorized, plus the browser
  tool's own screenshot directory. Anywhere else -- ``![x](~/Pictures/id.png)`` --
  is refused before a single metadata probe, because "any readable raster on
  the host" is not what the reader of a chat channel agreed to receive. The
  browser directory is admitted because it holds only what the ``browser``
  tool's ``screenshot`` op wrote while the agent drove it, and because the
  gateway pins that directory under its data home
  (:func:`kiro_crew.browser_snapshots.snapshot_dir`) rather than under any
  working directory, so a screenshot the agent was asked to send could
  otherwise never be sent inline -- and admitting it grants nothing the
  explicit ``file_send`` tool does not already deliver from that same
  directory. The read below is pinned to whichever root admitted the
  path, so a linked ancestor inside one root cannot reach outside it -- and the
  browser root is pinned by its CANONICAL spelling (real data home, literal
  leaf), so replacing the snapshot directory itself with a link admits nothing.
  A channel that passes it also admits the session's own ``$KIROCREW_SCRATCH``
  directory (:func:`session_scratch_root`), where the agent is told to stage
  screenshots: one allocation under the managed scratch root, pinned the same
  canonical way, never the managed root or another runtime's allocation
* a denylist check (:func:`kiro_crew.security.is_sensitive_path`), so
  ``![x](~/.aws/credentials)`` cannot be turned into an upload
* a refusal to follow a symlink, so the bytes come from the inode the written
  path names rather than from wherever a link points
* a descriptor-pinned read (:func:`safe_read_file_bytes_nolink`), so a hardlinked
  inode, a non-regular file, or a final-component swap after the check is refused
  against the inode actually opened -- and the bytes it returns are the ones that
  travel
* a magic-byte allowlist, so only a real raster is sent -- an extension proves
  nothing, and ``.svg`` is scriptable markup rather than a raster
* per-message caps on file count and total bytes, so one reply cannot hand a
  transport a thousand references to the same 25 MiB file. The byte budget is
  handed to the read itself, so an oversize file is refused rather than allocated,
  and an optional per-file ceiling narrows that same read for a channel whose own
  limit sits below the aggregate

The per-channel upload half lands separately, so the core is reviewed and tested
on its own. :mod:`kiro_crew.discord.renderer` is the first consumer: it seals a
segment through :func:`extract_local_refs_off_loop` and uploads the result, and
holds the markup out of its live streaming frames with
:func:`hide_local_refs`.

All filesystem work here is blocking, so async callers MUST use
:func:`extract_local_refs_off_loop`, never :func:`extract_local_refs` directly.
"""

from __future__ import annotations

import asyncio
import logging
import ntpath
import os
import re
import string
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

from kiro_crew.agent_scratch import scratch_root as managed_scratch_root
from kiro_crew.browser_snapshots import snapshot_dir
from kiro_crew.file_uri import file_uri_path_text
from kiro_crew.hooks import (
    FileTooLargeError,
    is_unc_shape,
    safe_read_file_bytes_nolink,
    screen_windows_linked_ancestors,
    unc_probe_allowed,
)
from kiro_crew.messaging.literal_markers import _BLANK_LINE_RE  # noqa: F401 (re-exported)
from kiro_crew.messaging.literal_markers import is_code_indent  # noqa: F401 (re-exported)
from kiro_crew.messaging.literal_markers import (
    _MarkerReader,
    conservative_fallback_at,
    list_content_at,
)
from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime
from kiro_crew.messaging.split import iter_fence_spans
from kiro_crew.platform import binary_content_is_flagged
from kiro_crew.platform_compat import is_link_or_junction, short_path_name
from kiro_crew.security import (
    is_sensitive_path,
    redact_credentials,
    redact_exfiltration_urls,
    refuses,
)
from kiro_crew.widget_parse import mask_inline_code

logger = logging.getLogger(__name__)

#: Markdown inline-image OPENING: ``![alt](``. Stops at the opening paren and
#: captures no destination -- the destination is walked from the text after the
#: match by :func:`md_destination`, because a lazy ``[^)\s]+`` capture truncates
#: an ordinary ``screenshot(1).png`` at its inner ``)``, and a greedy one makes
#: ``finditer`` swallow every later image on the SAME line into one match.
#:
#: The alt capture accepts backslash escapes (``(?:[^\]\\]|\\.)*``) because a
#: caption may legally contain an escaped bracket -- ``![Revenue \[Q1\]](p.png)``.
#: A plain ``[^\]]*`` stops at that escaped ``]``, the whole pattern then fails to
#: match, and the image is never seen at all.
IMAGE_MD_RE = re.compile(r"!\[((?:[^\]\\]|\\.)*)\]\(")


@dataclass(frozen=True)
class ImageOpener:
    """One ``![alt](`` opener, as :data:`IMAGE_MD_RE` would match it."""

    #: Offset of the ``!``.
    start: int
    #: Offset just past the ``(``, where the destination begins.
    end: int
    #: The alt text as written, escapes intact (the pattern's group 1).
    alt: str


def _label_run_end(text: str, start: int) -> int:
    r"""Where the label run of the opener at *start* stops.

    The run is :data:`IMAGE_MD_RE`'s ``(?:[^\]\\]|\\.)*`` read by hand: any
    character but ``]`` and a backslash, or a backslash followed by any character
    except a line break. Scanned here rather than by the pattern so that no regex
    is ever retried over the text.
    """
    i = start + 2
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "]":
            break
        if ch == "\\":
            if i + 1 < n and text[i + 1] != "\n":
                i += 2
                continue
            break
        i += 1
    return i


def _image_label(text: str, start: int) -> tuple[ImageOpener | None, int]:
    """The opener at *start* if its label closes with ``](``, and where its run stops.

    The label run is tokenised the same way from every opener inside it: an
    inner ``![`` is either an escaped ``\\!`` or a plain ``!`` followed by a plain
    ``[``, so the token after it starts at the same offset in both runs. Every
    opener inside the run therefore stops where this one stops and closes (or
    fails to close) exactly as this one does, which is what lets a caller skip
    the whole run after one attempt instead of rescanning it from each opener.
    """
    run_end = _label_run_end(text, start)
    if text.startswith("](", run_end):
        return ImageOpener(start, run_end + 2, text[start + 2 : run_end]), run_end
    return None, run_end


def iter_image_matches(text: str) -> Iterator[ImageOpener]:
    """Yield the openers ``IMAGE_MD_RE.finditer(text)`` matches, in linear time.

    ``finditer`` retries the pattern from every ``![``, and each failed attempt
    scans the rest of the label run, so text made of many unclosed openers costs
    quadratic time. Here a failed attempt skips its whole run (see
    :func:`_image_label`), so each character is scanned a bounded number of times.
    """
    pos = 0
    while True:
        start = text.find("![", pos)
        if start < 0:
            return
        opener, run_end = _image_label(text, start)
        if opener is not None:
            yield opener
            pos = opener.end
        else:
            pos = max(run_end, start + 2)


#: Unwraps a markdown backslash escape to the character it escaped.
_MD_ESCAPE_RE = re.compile(r"\\(.)")

#: Characters a backslash may legally escape inside a markdown destination. A
#: backslash before anything else is a literal -- most importantly a Windows path
#: separator (``C:\Users\me\shot.png``).
_MD_ESCAPABLE = frozenset("()[]\\<>\"'")

#: Deepest parenthesis nesting a destination may hold, its own opening ``(``
#: counted as the first level, so 32 nested pairs inside it are allowed as in
#: cmark. A ``(`` past it makes the destination unclosable. No real path nests
#: that deep, and the bound is what keeps a text of nested images linear: a
#: character can then sit inside at most this many destinations that are walked.
_MAX_DESTINATION_PAREN_DEPTH = 33

#: Prefixes of destinations that are not a local file. NOT the classifier: `//`
#: is ambiguous, so this tuple is a necessary condition and not a sufficient
#: one. Both directions call :func:`is_remote_destination` instead -- testing
#: this tuple directly is exactly the bug that predicate exists to fix, because
#: it reads a roaming profile's own UNC attachment path as a remote URL.
#: Exported for the grammar (and the tests that pin it), not as an entry point.
REMOTE_PREFIXES = ("http://", "https://", "data:", "//")


def is_remote_destination(dest: str) -> bool:
    """Whether *dest* names something other than a local file.

    The ``//`` prefix is ambiguous and both readings are real. It is a
    protocol-relative URL, and on Windows it is also the forward-slash spelling
    of a UNC path -- which is the ONLY spelling a markdown destination can carry
    for one, because a backslash before ASCII punctuation is dropped by the
    CommonMark parser that reads it (``chat_attachments._posix_separators``). A
    roaming profile puts the data home itself on a share, so a stored attachment
    on such a host is spelled exactly like a protocol-relative URL.

    Telling the two apart needs no new policy: ``unc_probe_allowed`` is the
    lexical allowlist the filesystem gate in :func:`local_destination` already
    applies, admitting only paths under directories this gateway itself writes
    to. Reusing it here means a ``//`` destination is reclassified as local only
    where reading it was already permitted, and an attacker-chosen
    ``//evil/share/x.png`` keeps the old answer -- so this opens no SMB probe the
    gate did not already allow, and the check never touches the network to
    decide. On POSIX a UNC path does not exist, so every ``//`` destination stays
    remote there.
    """
    if not dest.lower().startswith(REMOTE_PREFIXES):
        return False
    if os.name == "nt" and is_unc_shape(dest) and unc_probe_allowed(dest):
        return False
    return True


#: Machine-readable reason a reference was not turned into an upload. A caller
#: that needs different wording, a different language, or a different channel
#: affordance branches on these rather than parsing the prose.
REASON_NOT_ABSOLUTE = "not_absolute"
REASON_MISSING = "missing"
REASON_SYMLINK = "symlink"
REASON_SENSITIVE = "sensitive"
REASON_UNREADABLE = "unreadable"
REASON_NOT_RASTER = "not_raster"
REASON_OVER_BYTE_BUDGET = "over_byte_budget"
#: One file larger than the per-file ceiling, vs the whole message referencing
#: more files than the count cap allows.
REASON_OVER_FILE_BYTES = "over_file_bytes"
REASON_OVER_FILE_CAP = "over_file_cap"


@dataclass(frozen=True)
class Rejection:
    """One reference that could not be sent, and why.

    Structured rather than a pre-formatted sentence: the wording belongs to
    whatever surface displays it, and a channel-neutral module that bakes English
    into its return value cannot be localized or branched on. ``str()`` renders
    the default prose, so a caller that just wants a line to append does not have
    to know the shape.
    """

    #: The markdown destination as written, or empty for a message-level refusal
    #: that names no single reference.
    dest: str
    #: One of the ``REASON_*`` codes above.
    reason: str
    #: Human-readable explanation, without the destination or brackets.
    detail: str

    def __str__(self) -> str:
        if not self.dest:
            return f"[{self.detail}]"
        return f"[{self.dest} — not sent: {self.detail}]"


@dataclass(frozen=True)
class OutboundFile:
    """One local file a transport should upload alongside the message text.

    **The bytes are the payload; the path is provenance.** A transport uploads
    :attr:`data` and MUST NOT re-open :attr:`path`. Everything this module
    validated -- the denylist, the symlink refusal, the descriptor-pinned read,
    the byte-signature check -- was validated against the inode these bytes came
    from. Re-opening the path later resolves the name a second time, and anything
    that can write to the directory (another agent turn, a subagent, a cron)
    could have replaced the file in between, so a path-based upload would send
    something no gate here ever saw.

    :attr:`path` is still worth carrying: it supplies the filename a transport
    puts on the upload, and it is what a log line or a rejection needs to name.
    """

    #: Absolute path the bytes were read from. Provenance and filename only --
    #: never re-open it.
    path: str
    #: The exact bytes to upload, as validated.
    data: bytes
    #: The markdown alt text, unescaped. Empty when the reference had none. A
    #: transport that supports per-file descriptions should send it; the file
    #: keeps it either way, so the caption is not lost when the markup is cut.
    alt: str
    #: The type the file's leading bytes say it is -- never its extension.
    mime: str

    @property
    def size_bytes(self) -> int:
        """Bytes to upload. Derived from :attr:`data`, so it cannot disagree."""
        return len(self.data)


@dataclass(frozen=True)
class ExtractLimits:
    """Per-message budgets.

    Deliberately separate constants from the artifact-registration budgets in
    :mod:`kiro_crew.image_artifacts`, which happen to carry the same numbers:
    that budget bounds bytes copied into the artifact store, this one bounds
    bytes handed to a transport. Tying them to one symbol would make a change
    for one resource silently retune the other.
    """

    #: Local references considered per message. Counts every reference that
    #: reaches validation, including ones then rejected -- so a reply full of
    #: unreadable paths cannot make this loop do unbounded filesystem work, and
    #: the rejection list it produces stays bounded too.
    max_files: int = 12
    #: Total bytes this message may hand a transport. A per-FILE ceiling is the
    #: channel's own, and much lower; this only bounds the aggregate. It is also a
    #: MEMORY bound: extraction holds the validated bytes until the transport has
    #: sent them, and each read is capped at what remains, so one message's peak
    #: is this value plus one byte rather than the size of whatever it referenced.
    max_total_bytes: int = 64 * 1024 * 1024
    #: Optional per-file ceiling, for a channel whose own limit sits below the
    #: aggregate (Discord's 10 MiB, say). A file over it is REJECTED here, with
    #: its markup left in the text, so the channel never has to drop an
    #: already-validated file after extraction has cut the reference out -- which
    #: would be the silent drop this module exists to prevent. ``None`` leaves the
    #: aggregate as the only byte bound.
    max_file_bytes: int | None = None


@dataclass
class ExtractResult:
    """What a transport needs in order to send the reply.

    ``rewritten_text`` is the message minus the markup of every extracted file.
    Everything else -- a rejected file, a reference inside a code fence, a remote
    URL -- is left exactly as written.
    """

    rewritten_text: str
    files: list[OutboundFile] = field(default_factory=list)
    #: Why each reference was not turned into an upload. Surface these; the whole
    #: point of this module is that they are not swallowed. ``str()`` on one gives
    #: a ready-to-append line, and :attr:`Rejection.reason` is there for a caller
    #: that wants to branch or re-word.
    rejections: list[Rejection] = field(default_factory=list)


def unescape_md(text: str) -> str:
    """Undo markdown backslash escaping, so a caption reads as written."""
    return _MD_ESCAPE_RE.sub(r"\1", text)


def _walk_destination(rest: str) -> tuple[str | None, int]:
    """Walk a markdown destination, returning it and how much text it consumed.

    *rest* is the text immediately after ``![alt](``. The return is the
    destination (``None`` when it never closes) and the offset just past the
    closing paren, so a caller that needs to CUT the markup uses the same walk
    that produced the destination. Deriving that closing paren a second time from
    the same text is how two passes end up disagreeing on where markup ends and
    prose resumes.

    Markdown allows unescaped parentheses in a destination as long as they
    balance, which is exactly the common ``screenshot(1).png`` case, so this
    tracks depth rather than stopping at the first ``)``. Inside a ``<...>`` wrap
    that opens the destination (:func:`angle_destination_close`) a parenthesis is a
    character, as CommonMark reads it, because the composer wraps exactly the paths
    whose parentheses may not balance (``</tmp/p(aren/x.png>``). Backslash escapes are
    honoured only before markdown-significant characters
    (:data:`_MD_ESCAPABLE`): a native Windows path is ``C:\\Users\\me\\shot.png``,
    and treating every backslash as an escape strips the separators and leaves a
    path that cannot resolve.

    :func:`kiro_crew.constants.md_link_destination` is the parenthesis grammar of
    this walk as a regex unit, bounded to one nesting level with escaped
    parentheses and a ``[`` that opens a nested ``[label](`` refused, for the channel
    renderers and the display-safety screen that compose it into one ``re.sub``
    pass. Wherever it matches it closes at the same ``)`` as this walk, except in
    an angle destination whose parentheses do not balance: the unit has no angle
    form, so it counts them and closes at another ``)``. Only the text can differ,
    because this walk drops the
    backslash of an escaped non-parenthesis character and :func:`_finish_destination`
    rewrites or rejects what it collected once the close is found. Neither moves the end.
    ``test/test_markdown_link_parentheses.py`` pins the shared end.
    """
    depth = 1
    out: list[str] = []
    # Indices into `out` of characters that arrived escaped, so the finish can
    # tell a `\>` in the path from the `>` that closes a `<...>` wrap.
    escaped: set[int] = set()
    # The `>` closing the angle destination this walk opens with, else -1. Inside
    # it a parenthesis is a character, as in CommonMark, so the composer's
    # `</tmp/p(aren/x.png>` closes at the `)` after its `>`.
    angle_close = _angle_destination_after(rest, 0)
    i = 0
    while i < len(rest):
        ch = rest[i]
        if ch == "\\" and i + 1 < len(rest) and rest[i + 1] in _MD_ESCAPABLE:
            # A real markdown escape: keep the escapee, and never let it move the
            # paren depth.
            escaped.add(len(out))
            out.append(rest[i + 1])
            i += 2
            continue
        if i > angle_close:
            if ch == "(":
                depth += 1
                if depth > _MAX_DESTINATION_PAREN_DEPTH:
                    return None, 0
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return _finish_destination("".join(out), escaped), i + 1
        out.append(ch)
        i += 1
    return None, 0


def angle_destination_close(markup: str, start: int) -> int:
    """Index of the ``>`` closing the angle destination opened by ``markup[start]``, or ``-1``.

    ``markup[start]`` is the ``<`` of a ``<...>`` destination. CommonMark closes it
    at the first unescaped ``>``; an unescaped ``<`` or a line break before that
    means it is no angle destination, and the parenthesis walk reads it as a bare
    one. The tokenisation is :func:`_walk_destination`'s. Each scan stops at the
    next ``<``, so scans started from different ``<`` never overlap.
    """
    i = start + 1
    while i < len(markup):
        ch = markup[i]
        if ch == "\\" and i + 1 < len(markup) and markup[i + 1] in _MD_ESCAPABLE:
            i += 2
            continue
        if ch == ">":
            return i
        if ch in "<\r\n":
            return -1
        i += 1
    return -1


def _angle_destination_after(markup: str, start: int) -> int:
    """:func:`angle_destination_close` for a destination starting at ``markup[start]``.

    *start* is just past the ``(`` that follows a link's ``]``. CommonMark allows
    blanks before the ``<``; anything else first means a bare destination, ``-1``.
    """
    i = start
    while i < len(markup) and markup[i] in " \t":
        i += 1
    if i < len(markup) and markup[i] == "<":
        return angle_destination_close(markup, i)
    return -1


def angle_wrap_close(markup: str, start: int, limit: int) -> int:
    """Index of the first unescaped ``>`` in ``markup[start:limit]``, or ``-1``.

    *markup* is RAW markdown and *start* is just past a destination's opening
    ``<``. A backslash before a character in :data:`_MD_ESCAPABLE` makes the pair
    one token, so the ``\\>`` the composer writes for a ``>`` in a path never
    closes the wrap -- the same tokenisation :func:`_walk_destination` uses, so a
    caller that cuts the raw markup closes the wrap where the scanner did.
    """
    i = start
    while i < limit:
        ch = markup[i]
        if ch == "\\" and i + 1 < limit and markup[i + 1] in _MD_ESCAPABLE:
            i += 2
            continue
        if ch == ">":
            return i
        i += 1
    return -1


_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")


def _has_url_scheme(dest: str) -> bool:
    """Whether *dest* opens with a URL scheme (``https:``, ``file:``, ``data:``).

    A Windows drive letter is a path, so a scheme here is at least two characters.
    Read with one ``partition`` rather than a regex, so its cost stays linear in
    a destination the model wrote.
    """
    scheme, colon, _ = dest.partition(":")
    return (
        bool(colon)
        and len(scheme) >= 2
        and scheme[0].isascii()
        and scheme[0].isalpha()
        and all(char in _SCHEME_CHARS for char in scheme)
    )


_PERCENT_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


class _WrappedPath(str):
    """A local path read from inside a ``<...>`` wrap, already decoded.

    Every writer of a picture destination wraps a path holding ``#``, ``?`` or
    ``%`` and writes ``%`` as ``%25`` inside the wrap (``mdImageDest`` in
    ``website/src/utils/fileTokens.ts``, ``chat_attachments._encode_destination``),
    and the dashboard reads such a wrap as the whole path. So
    :func:`strip_url_syntax` keeps its ``#`` and ``?``: in a wrapped path they are
    folder or file name characters, never a query or fragment.
    """

    __slots__ = ()


def _percent_decode(dest: str) -> str:
    """*dest* percent-decoded once, or as written when that is not valid encoding.

    Mirrors the dashboard's ``decodeLocalPath``: a ``%`` not followed by two hex
    digits, bytes that are not UTF-8, or a decoded control character keep the
    raw form rather than a guess at it.
    """
    if "%" not in dest or _PERCENT_ESCAPE_RE.search(dest):
        return dest
    try:
        decoded = urllib.parse.unquote(dest, errors="strict")
    except UnicodeDecodeError:
        return dest
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        return dest
    return decoded


def _finish_destination(raw: str, escaped: set[int] | frozenset[int] = frozenset()) -> str | None:
    """Strip the optional ``<...>`` wrapper or trailing ``"title"`` from *raw*.

    *escaped* holds the indices of *raw* whose character arrived backslash-escaped;
    an escaped ``>`` is part of the path, never the close of a ``<...>`` wrap.
    """
    if "\r" in raw or "\n" in raw:
        return None
    dest = raw.strip()
    lead = len(raw) - len(raw.lstrip())
    # `<...>` is markdown's explicit way to write a destination containing spaces
    # (`![c](</tmp/generated images/c.png>)`). Unwrap it and DON'T split on
    # whitespace: inside the brackets a space is part of the path, not the
    # separator before a `"title"`.
    if dest.startswith("<"):
        # The wrap closes at the first UNESCAPED `>`, as in CommonMark: the
        # composer writes a `>` in the path as `\>` (a POSIX data home `a>b`).
        end = next(
            (j for j, ch in enumerate(dest) if ch == ">" and j + lead not in escaped),
            -1,
        )
        if end == -1:
            return None  # unterminated -- don't guess at the path
        dest = dest[1:end].strip()
        if not _has_url_scheme(dest):
            dest = _WrappedPath(_percent_decode(dest))
    # Bare destination: a `"title"` suffix is separated by whitespace, so the path
    # ends at the first space.
    elif " " in dest or "\t" in dest:
        dest = re.split(r"[ \t]", dest, maxsplit=1)[0]
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in dest):
        return None
    return dest or None


def md_destination(rest: str) -> str | None:
    """The markdown link destination in the text after ``![alt](``.

    ``None`` when the destination never closes (malformed, or a ``(`` that
    belongs to prose).
    """
    return _walk_destination(rest)[0]


class _ParenIndex:
    """The ``)`` that closes each ``(`` of one text, under :func:`_walk_destination`'s rules.

    Built in one pass, so finding where a destination ends is a lookup rather
    than a walk to the end of the text from every image. The tokenisation is the
    walk's: a backslash before a character in :data:`_MD_ESCAPABLE` makes the pair
    one token that never moves the depth. A ``(`` maps to nothing when no ``)``
    closes it before the next line break -- a destination holding a line break is
    refused by :func:`_finish_destination` however it closes -- or when the walk
    from it would pass :data:`_MAX_DESTINATION_PAREN_DEPTH` first. Each character
    then lies inside at most that many destinations that are walked, so walking
    every image's destination stays linear in the text.

    The index is exact for a destination that starts right after the ``(`` of an
    :data:`IMAGE_MD_RE` opener: that ``(`` follows a ``]``, never a backslash, so
    it is a token of its own here exactly as it is for a walk started after it.

    A destination that opens with an angle wrap is walked from the wrap's ``>`` at
    depth one, so it closes at the ``)`` that pops whatever is on top of the stack
    there; with nothing open, a stand-in is pushed to take that place, which no
    other walk's answer can see. Many wraps can close at that one ``)``, so only
    the wrap itself is walked: :func:`_finish_destination` reads nothing past its
    ``>``, and wraps never overlap, so these walks stay linear too. The pass itself
    counts every parenthesis, so a walk from any other ``(`` reads exactly as before.
    """

    def __init__(self, text: str) -> None:
        # The ``)`` that pops each stack entry, and the last push that took the stack
        # past the depth cap above it: an entry at stack index ``s`` is that deep once
        # the stack holds ``s + _MAX_DESTINATION_PAREN_DEPTH + 1`` entries, so a walk
        # from it stops there before it closes.
        self._pops: dict[int, int] = {}
        self._capped_at: dict[int, int] = {}
        # For a destination that opens with an angle wrap, keyed by its ``(``: the
        # entry whose ``)`` closes it, and the wrap's ``>``.
        self._wrapped: dict[int, tuple[int, int]] = {}
        # Just past each wrap's ``>``, the ``(`` its destination opened at.
        wrap_ends: dict[int, int] = {}
        stack: list[int] = []
        after_bracket = False
        i = 0
        n = len(text)
        while i < n:
            opened_at = wrap_ends.pop(i, None)
            if opened_at is not None:
                if not stack:
                    stack.append(-1 - i)
                self._wrapped[opened_at] = (stack[-1], i - 1)
            ch = text[i]
            if ch == "\\" and i + 1 < n and text[i + 1] in _MD_ESCAPABLE:
                after_bracket = False
                i += 2
                continue
            if ch == "(":
                stack.append(i)
                deep = len(stack) - _MAX_DESTINATION_PAREN_DEPTH - 1
                if deep >= 0:
                    self._capped_at[stack[deep]] = i
                if after_bracket:
                    angle_close = _angle_destination_after(text, i + 1)
                    if angle_close != -1:
                        wrap_ends[angle_close + 1] = i
            elif ch == ")":
                if stack:
                    self._pops[stack.pop()] = i
            elif ch in "\r\n":
                stack.clear()
            after_bracket = ch == "]"
            i += 1

    def walk(self, text: str, start: int) -> tuple[str | None, int]:
        """:func:`_walk_destination` of ``text[start:]``, where ``text[start - 1]`` is ``(``."""
        opened = start - 1
        wrapped = self._wrapped.get(opened)
        entry, walked_from = wrapped if wrapped is not None else (opened, opened)
        close = self._pops.get(entry)
        if close is None or self._capped_at.get(entry, -1) > walked_from:
            return None, 0
        if wrapped is not None:
            # Many wraps can close at one `)`, and the finish reads nothing past
            # the wrap's `>`, so only the wrap is walked.
            return _walk_destination(text[start : walked_from + 1] + ")")[0], close + 1 - start
        return _walk_destination(text[start : close + 1])


def iter_image_destinations(text: str) -> Iterator[tuple[ImageOpener, str | None, int]]:
    """Each :func:`iter_image_matches` match with its walked destination and length.

    The destination is ``md_destination(text[opener.end:])``. The length is
    what that walk consumed when the destination is set; callers read it only
    then, and it may be ``0`` when the destination is ``None``. Both come
    through :class:`_ParenIndex`, so many images in one text do not each re-walk
    the rest of it.
    """
    index: _ParenIndex | None = None
    for opener in iter_image_matches(text):
        if index is None:
            index = _ParenIndex(text)
        dest, consumed = index.walk(text, opener.end)
        yield opener, dest, consumed


def _inside(offset: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= offset < end for start, end in spans)


def seam_carries_markup_debt(source_head: str, tail: str) -> bool:
    r"""True when sealing *source_head* away changes how the extraction reader
    classifies the literalness of the point where *tail* resumes.

    This is the ONE seam check for a stream splitter that seals a prefix chunk
    and continues a live tail (Discord's ``_rotate_on_length``). The tail is
    later scanned ALONE by :func:`iter_local_refs`, and a marker ANYWHERE in it
    is judged by :func:`_literal_image_marker` reading the tail with the sealed
    prefix gone. In the full source that same marker is judged with the prefix
    still present. A LEAK is exactly a disagreement between the two readings:

      * the full text reads a marker LITERAL (an unclosed inline-code run, an
        odd backslash escape, an open fence, or a four-wide indent opened in the
        sealed prefix still covers it) but the tail alone reads it REAL -- the
        semantic seal then uploads a file the author wrote as literal text; or
      * the full text reads a marker REAL but the tail alone reads it LITERAL
        (a mid-line cut left the tail beginning tab-led, so the tail reads as
        indented code while the source line was not indented) -- the seal drops
        it and ships the raw local path as display text.

    Rather than enumerate opener families (backtick, backslash, fence, indent)
    and re-derive each at the seam -- the losing game that drew one review block
    per family -- this asks two questions, both answered by the extraction
    reader's own primitives:

      1. Does the sealed prefix END INSIDE an open inline-code span? The tail is
         sealed later WITHOUT the prefix, possibly across more than one further
         seal, so any inline-code span the prefix opens and never closes is lost
         the instant the prefix is sealed away. A marker the full text keeps
         literal because that span still covers it (``\`\`example ... \`![a]\`
         and ![b]() ... \`\``) then reads REAL once the tail is scanned alone.
         The ref-set at the rotation seam cannot see this -- the tail still
         carries the closing delimiter AT THAT INSTANT -- so it must be caught as
         an open opener in the prefix. ``mask_inline_code`` masks only balanced
         inline-code pairs, so a surviving backtick in the masked prefix is
         exactly an opener with no closer before the seam. The mask is bounded to
         the seam's own blank-line block via :func:`_block_bounds`, the SAME
         segmentation the reader uses -- masking the whole prefix instead would
         pair two unmatched backticks in separate paragraphs and miss a still-open
         opener in the seam's own block.
      2. Does a synthetic marker at the tail's own resume point (first line, past
         leading whitespace) classify differently with the prefix present than
         without it? This covers escape debt, a four-wide indent flip in either
         direction (including the tab-led tail, where the reader keys its indent
         verdict off the marker's column), and any fence/inline opener that
         changes the FIRST line's reading -- present or arriving later.
      3. Does an indented probe line after the tail's first line read real alone
         but literal with the prefix, by list structure? List content
         (``list_content_lines``) depends on earlier lines, so a mid-line cut can
         turn the tail's first line into a list item that the source line is
         not. A source that reads the line as code only by its conservative rule
         (a loose list, a ``<`` line or a lone carriage return keeps no list
         content) is not debt.

    Any other disagreement degrades. ``_literal_image_marker`` folds all four contexts
    with the block segmentation the real reader uses. Empty inputs return False.
    """
    if not source_head or not tail:
        return False
    # Check 1: an inline-code opener in the sealed prefix with no closer before
    # the seam. A backtick INSIDE a fenced span is the fence's own delimiter, not
    # an inline opener, and the fence-aware per-chunk span scan owns that case --
    # so a seam sitting inside an open fence is literal in both readings and
    # skipped here. Otherwise the mask must be BLOCK-BOUNDED exactly as the
    # extraction reader bounds it: a surviving backtick is only debt when it
    # opened in the SAME blank-line-bounded block the seam ends in. Masking the
    # whole post-fence prefix instead crossed blank-line boundaries the reader
    # treats as block breaks, so two unmatched backticks in separate paragraphs
    # cancelled each other and a still-open opener in the seam's own block went
    # unseen. ``_block_bounds`` is the reader's own segmentation, shared so the
    # two cannot drift; the block that HOLDS the seam is the one ending at it, so
    # the last character of the sealed prefix (offset ``seam - 1``) selects it.
    seam = len(source_head)
    fenced = list(iter_fence_spans(source_head))
    if any(start < seam <= end for start, end in fenced):
        pass  # seam inside an open fence: owned by the per-chunk span scan
    else:
        block_start, _block_end = _block_bounds(source_head, seam - 1, fenced)
        if "`" in mask_inline_code(source_head[block_start:seam]):
            return True
    # Check 2: a synthetic probe at the tail's first-line resume point. Placed
    # past leading newlines and the first line's own indentation, because the
    # reader keys its indent/inline verdict off the marker's column within its
    # line; a probe at raw column 0 would erase the tab-led-tail indentation
    # debt this must catch.
    probe = "![]("
    base = len(source_head)
    newlines = len(tail) - len(tail.lstrip("\n"))
    first_line = tail[newlines:].split("\n", 1)[0]
    indent = len(first_line) - len(first_line.lstrip(" \t"))
    at = newlines + indent
    tail_probe = tail[:at] + probe + tail[at:]
    full_probe = source_head + tail_probe
    tail_verdict = _literal_image_marker(tail_probe, at, list(iter_fence_spans(tail_probe)))
    full_verdict = _literal_image_marker(full_probe, base + at, list(iter_fence_spans(full_probe)))
    # A probe the source reads as real only because its indented line is list
    # content is indented code to the tail alone, as it was to both before list
    # content counted, so it is no debt. shortcut: such a marker right after a
    # cut ships as text, as before; carry list state across the seam to upload it.
    if tail_verdict != full_verdict and not (
        tail_verdict and list_content_at(full_probe, base + at)
    ):
        return True
    # Check 3: an indented probe line after the tail's first line. Whether such
    # a line is list content depends on the lines before it, and a mid-line cut
    # can make the tail's first line a list item alone but not in the source
    # (``x`` | ``1. a``). Only that direction can upload literal text: after the
    # first line, the tail alone never holds list content the source does not.
    # Where the source reads the line as code only by its conservative rule, the
    # tail's reading is the one list structure gives, so it is no debt; degrading
    # there would ship every picture in the segment as text.
    at = newlines + len(first_line)
    tail_probe = tail[:at] + "\n    " + probe + tail[at:]
    full_probe = source_head + tail_probe
    at += 5
    return (
        not _literal_image_marker(tail_probe, at, list(iter_fence_spans(tail_probe)))
        and _literal_image_marker(full_probe, base + at, list(iter_fence_spans(full_probe)))
        and not conservative_fallback_at(full_probe, base + at)
    )


def _block_bounds(text: str, offset: int, fenced: list[tuple[int, int]]) -> tuple[int, int]:
    """The ``[start, end)`` of the inline-code block that holds *offset*.

    A block is bounded by fenced spans and blank lines -- the segmentation the
    extraction reader keys its inline-code verdict off. Shared by
    :func:`_literal_image_marker` (which masks the block that holds a marker) and
    :func:`seam_carries_markup_debt` (which masks the block a sealed prefix ends
    in) so the two cannot drift into disagreeing about where a block begins.
    """
    return _MarkerReader(text, fenced).block_bounds(offset)


def _literal_image_marker(text: str, offset: int, fenced: list[tuple[int, int]]) -> bool:
    return _MarkerReader(text, fenced).literal(offset)


#: Windows extended-length path prefix (``\\?\``). ``os.readlink`` returns a
#: symlink target in this form, and its ``?`` is part of the prefix, not a URL
#: query delimiter -- so the query/fragment split below must not run on it.
_EXTENDED_LENGTH_PREFIX = "\\\\?\\"


def strip_url_syntax(raw_dest: str) -> str:
    r"""A markdown destination with URL syntax removed, ready for the filesystem.

    Drops anything after ``?`` or ``#`` -- a local path has no query or fragment,
    so those would be taken for part of the filename -- and unwraps ``file://``.
    A path read from a ``<...>`` wrap (:class:`_WrappedPath`) is already the
    whole path and is returned unchanged.

    A Windows extended-length path (``\\?\C:\...``, or the share spelling
    ``\\?\UNC\server\share``) is returned unchanged: its ``?`` belongs to the
    prefix, not to a query string, and such a path never carries a ``file://``
    scheme. The full string therefore reaches the UNC gate, where the share,
    device and object-namespace spellings are refused and a drive-local path is
    not. Mirrors the fold in ``hooks.validate_file_path``.
    """
    if raw_dest.startswith(_EXTENDED_LENGTH_PREFIX) or isinstance(raw_dest, _WrappedPath):
        return raw_dest
    clean = raw_dest.split("?", 1)[0].split("#", 1)[0]
    if clean.startswith("file://"):
        clean = file_uri_path_text(clean)
    return clean


def local_destination(raw_dest: str) -> Path | None:
    """Resolve a markdown destination to an absolute local path, or ``None``.

    ``None`` means not a plain absolute path: a relative one (no stable meaning
    off the agent's working directory) or a string the OS refuses. Existence and
    the denylist belong to the caller, which is where the two directions differ --
    registration skips silently, extraction reports a reason -- so only the
    normalization is shared.
    """
    try:
        clean = strip_url_syntax(raw_dest)
    except (OSError, RuntimeError, ValueError):
        return None
    return local_path(clean)


def local_path(clean: str) -> Path | None:
    """Resolve a raw filesystem path to an absolute local path, or ``None``.

    The checks of :func:`local_destination` without its markdown reading. A path
    a record stores as a path (an attachment list, a sent file's record) has no
    query or fragment, so its ``#`` and ``?`` are name characters and stay.
    """
    try:
        if os.name == "nt" and is_unc_shape(clean) and not unc_probe_allowed(clean):
            return None
        path = Path(clean).expanduser()
        # The EXPANDED form is screened too, since expansion is what actually
        # gets stat-ed downstream: `~` resolving to a roaming-profile home can
        # surface a UNC shape the raw text did not have. Still lexical with
        # respect to the PATH (`expanduser` reads the environment, or the
        # local account database for `~user` -- never the path itself), so
        # the documented lexical-only contract holds. Mirrors the both-forms
        # screening in dashboard/handlers/themes.py::_resolve_local_source.
        if os.name == "nt" and is_unc_shape(str(path)) and not unc_probe_allowed(str(path)):
            return None
        if not path.is_absolute():
            return None
    except (OSError, RuntimeError, ValueError):
        # expanduser() raises RuntimeError for a `~user` with no home entry.
        return None
    return path


def _payload_is_flagged(data: bytes) -> bool:
    """Whether the shared binary egress scan flags the exact outbound bytes.

    Delegates the whole decision to ``platform.binary_content_is_flagged`` -- the
    one binary-content scan every file-delivery gate shares -- so this leg and
    those gates give one answer to one question. Two things follow from the
    delegation rather than from anything written here: a credential at UTF-16 or
    UTF-32 spacing is seen, because that scan ends in
    ``platform.wide_content_is_flagged``, and a container's own standard symbol
    table does not count as a credential, because that scan re-asks its positive
    with those tables masked. Both are properties of the shared scan, which is
    exactly why the decision belongs there and not here.

    This function holds no detector and no decode. All it adds is the refusal
    conversion this leg's contract needs: :func:`extract_local_refs` must never
    raise, since a reply has to go out even when nothing about its attachments can
    be decided, so a scan that cannot answer becomes a flagged verdict here rather
    than an exception. Flagged is the fail-closed direction: the caller turns it
    into a rejection and the bytes stay on the host. A composed host whose
    credential policy fails to load therefore refuses the upload, which is the
    same answer it gives the owner-facing gates by raising.

    Synchronous, like the scan it calls: the module's async callers reach it
    through :func:`extract_local_refs_off_loop`, which already runs this whole
    path in a thread, so the CPU work stays off the event loop.
    """
    try:
        return binary_content_is_flagged(data)
    except Exception:
        logger.warning("outbound file payload scan failed", exc_info=True)
        return True


@dataclass(frozen=True)
class ApprovedRoot:
    """One directory an outbound reference may name, and how its read is pinned.

    ``lexical`` is the spelling a destination is compared against, as the agent
    sees it. ``read_root`` is what the descriptor-pinned read must contain the
    opened file in, and ``read_root_is_canonical`` says whether that spelling is
    handed over literally (already resolved here) or resolved by the read.
    """

    lexical: str
    read_root: str
    read_root_is_canonical: bool = False


def session_scratch_root(scratch_root: str) -> ApprovedRoot | None:
    """The session's own ``$KIROCREW_SCRATCH`` directory as a root, or ``None``.

    *scratch_root* is the directory the runtime serving the session exposes as
    ``$KIROCREW_SCRATCH`` (``providers.base.Provider.work_scratch_dir``), handed
    over by the channel dispatcher. The agent is told to stage screenshots there,
    and it is never inside a working directory, so without this root no image the
    agent staged as instructed could travel inline.

    Admitted only when it is ONE allocation: an absolute, existing directory that
    is not itself a link or junction, whose parent resolves to the managed scratch
    root (``agent_scratch.scratch_root``). Anything wider -- the managed root
    itself, the data home, ``/`` -- or anything elsewhere answers ``None``, so a
    wrong value can only lose this root, never widen it to another runtime's
    scratch.

    The read pin is CANONICAL, like the browser root's: the parent resolved, the
    allocation's leaf kept literal, so a link swapped in at the leaf after this
    check resolves the opened file outside the pin instead of moving the pin.
    """
    if not scratch_root or not os.path.isabs(scratch_root):
        return None
    lexical = os.path.abspath(scratch_root)
    path = Path(lexical)
    try:
        if is_link_or_junction(path) or not path.is_dir():
            return None
        parent = os.path.realpath(path.parent)
        if parent != os.path.realpath(managed_scratch_root()):
            return None
    except (OSError, ValueError):
        return None
    return ApprovedRoot(
        lexical=lexical,
        read_root=os.path.join(parent, path.name),
        read_root_is_canonical=True,
    )


def approved_roots(within_root: str, scratch_root: str = "") -> tuple[ApprovedRoot, ...]:
    """The directories an outbound reference may name, authorized first.

    *within_root* is the provider's resolved working directory, handed over by
    the channel dispatcher once the provider is acquired; its read pin is
    unchanged from before the browser root existed. The browser tool's
    screenshot directory comes second: its ``screenshot`` op writes only there,
    so it is the one place a screenshot the agent just took can be, and it is
    never inside a working directory by construction.

    The browser root's read pin is CANONICAL: the data home around it resolved
    (a ``/home`` alias or a dotfile manager's link to the data home is an
    ordinary layout), the ``browser-snapshots`` leaf kept literal and never
    followed. The read compares the opened descriptor's real path against that
    literal spelling, so a snapshot directory replaced by a link -- at rest or
    swapped in after this call -- resolves the file somewhere else and fails the
    comparison instead of moving the boundary there with it. The cwd keeps its
    resolved-by-the-read pin because a linked working directory is the layout
    it was authorized with.

    The session's own scratch directory comes last, and only when
    *scratch_root* passes :func:`session_scratch_root`.

    An empty *within_root* contributes nothing, so neither the browser root nor
    the scratch root ever stands in for an authorization the dispatcher withheld.
    """
    if not within_root:
        return ()
    snap = snapshot_dir()
    roots = (
        ApprovedRoot(lexical=os.path.abspath(within_root), read_root=within_root),
        ApprovedRoot(
            lexical=os.path.abspath(snap),
            read_root=os.path.join(os.path.realpath(snap.parent), snap.name),
            read_root_is_canonical=True,
        ),
    )
    scratch = session_scratch_root(scratch_root)
    return roots if scratch is None else (*roots, scratch)


def containing_root(path: Path, within_root: str, scratch_root: str = "") -> ApprovedRoot | None:
    """The approved root that lexically contains *path*, or ``None``.

    Lexical on purpose: ``abspath`` collapses ``..`` so a traversal spelling
    cannot land inside a root it names, and nothing here follows a link. The
    link cases belong to the read that follows, which is pinned to the root
    returned here and rechecks the opened descriptor's real path against it.

    On Windows a reply may also spell the root by its 8.3 short name, which
    ``GetFullPathNameW`` does not expand. The short spelling is asked of the
    ROOT only, which comes from configuration, and only after the long compare
    missed; a reply path is never probed. A reply that mixes long and short
    components inside the root matches neither spelling and stays refused.
    """
    target = str(path)
    for root in approved_roots(within_root, scratch_root):
        if lexically_within(target, root.lexical, os.path):
            return root
        if os.name == "nt":
            short = short_path_name(root.lexical)
            if short and short != root.lexical and lexically_within(target, short, os.path):
                return root
    return None


#: The extended-length prefix ``\\?\``. Only a drive-local spelling, this
#: prefix followed by ``X:\``, is read past it; ``\\?\UNC\...``,
#: ``\\?\Volume{...}``, a bare ``\\?\C:`` and every other namespace keep their
#: prefix, so they never compare equal to a drive-letter root.
_EXTENDED_PREFIX = "\\\\?\\"

#: The drive letters a drive-local extended path may name: ASCII only.
_DRIVE_LETTERS = frozenset(string.ascii_letters)

#: Prefixes of every other Win32 or NT namespace spelling (after ``/`` is read as
#: ``\``). None is a plain drive path, so the compare refuses them outright.
_NAMESPACE_PREFIXES = (_EXTENDED_PREFIX, "\\\\.\\", "\\??\\")


def _drive_local_extended_rest(path: str) -> str | None:
    r"""What follows ``\\?\`` when *path* is spelled ``\\?\X:\...``, else ``None``.

    Exact character checks: the prefix as written (no ``/`` for ``\``), then
    one ASCII letter, ``:`` and ``\``.
    """
    if not path.startswith(_EXTENDED_PREFIX):
        return None
    rest = path[len(_EXTENDED_PREFIX) :]
    if len(rest) >= 3 and rest[0] in _DRIVE_LETTERS and rest[1] == ":" and rest[2] == "\\":
        return rest
    return None


#: ASCII-only case fold. NTFS compares names through its own upcase table,
#: which does not fold every pair Unicode lowercasing does (U+212A KELVIN SIGN
#: and ``k`` are two names on disk), so a full Unicode fold could map a sibling
#: onto the root. Folding ASCII only can refuse a non-ASCII case variant of an
#: inside path, which fails closed.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _windows_containment_key(path: str) -> str | None:
    r"""*path* folded for the Windows containment compare, or ``None`` to refuse.

    A plain drive or share path goes through ``ntpath.abspath``, which on a
    Windows host ends in ``GetFullPathNameW``, the routine the open itself runs
    (``..`` and ``.`` collapsed, ``/`` read as ``\``, trailing dots and spaces
    dropped), so the key names the file the read opens. Any other namespace
    spelling (``\\?\UNC\``, ``\\.\``, ``\??\``, a volume GUID) is refused.

    Folding case assumes the usual case-insensitive directory. A directory
    marked case-sensitive (``fsutil file setCaseSensitiveInfo``, or one WSL
    created) can hold a sibling that folds onto the root; the descriptor-pinned
    read that follows refuses such a file, because it compares the opened
    file's real path against the root's.

    A drive-local ``\\?\X:\`` path is opened LITERALLY: Windows applies none of
    that normalisation under the prefix. Normalising it here would make the key
    name a different file from the one opened (``\\?\C:\ws.\x`` is a sibling
    directory named ``ws.``, not ``C:\ws``), so the prefix is dropped and the
    remainder is kept as written, and any segment whose meaning differs between
    the two spellings -- empty, ``.``, ``..``, ending in a dot or space, or
    holding ``/`` -- refuses the whole path.
    """
    extended = _drive_local_extended_rest(path)
    if extended is None:
        if path.replace("/", "\\").startswith(_NAMESPACE_PREFIXES):
            # ``\\?\UNC\``, ``\\.\``, ``\??\`` or a volume spelling: opened
            # literally, yet ``normpath`` would collapse its ``..``. Refused.
            return None
        key = ntpath.abspath(path)
    else:
        drive, _, rest = extended.partition("\\")
        segments = rest.split("\\") if rest else []
        if segments and segments[-1] == "":
            segments.pop()
        for segment in segments:
            if segment in ("", ".", "..") or "/" in segment or segment[-1] in ". ":
                return None
        key = drive + "\\" + "\\".join(segments)
    return key.translate(_ASCII_LOWER)


def lexically_within(target: str, root: str, pathmod: ModuleType = os.path) -> bool:
    r"""Whether *target* is *root* or lies under it, compared lexically.

    *pathmod* is the path module whose rules apply (``os.path`` in production;
    a test passes ``ntpath`` to check the Windows rules on any host). On POSIX
    the compare is exact on ``abspath``. On Windows both sides are folded by
    :func:`_windows_containment_key`; paths on different drives, or in another
    ``\\?\`` namespace, are never within.
    """
    try:
        if pathmod is not ntpath:
            key = pathmod.abspath(target)
            root_key = pathmod.abspath(root)
            return bool(pathmod.commonpath((key, root_key)) == root_key)
        win_key = _windows_containment_key(target)
        win_root = _windows_containment_key(root)
    except ValueError:
        # Different drives, or a string the OS refuses: not inside this root.
        return False
    if win_key is None or win_root is None:
        return False
    return win_key == win_root or win_key.startswith(win_root.rstrip("\\") + "\\")


def _inspect(
    dest: str,
    path: Path,
    alt: str,
    budget: int,
    max_file_bytes: int | None,
    within_root: str | None,
    scratch_root: str = "",
) -> OutboundFile | Rejection:
    """Decide whether *path* can be uploaded; return the file OR a rejection.

    ``budget`` is the bytes still available under the message's total cap and
    ``max_file_bytes`` the optional per-file ceiling. The tighter of the two is
    handed to the read itself, so an oversize file is refused by the read rather
    than after allocating it, and the rejection names which bound it hit.

    The read is what makes the result authoritative: a returned
    :class:`OutboundFile` carries the bytes that were checked, so nothing between
    here and the upload can substitute different content.
    """
    read_cap = budget
    over_reason = REASON_OVER_BYTE_BUDGET
    over_detail = "the message's upload budget is full"
    if max_file_bytes is not None and max_file_bytes <= read_cap:
        # Ties go to the per-file bound: it is the more actionable reason, and the
        # one a caller can act on by sending something smaller.
        read_cap = max_file_bytes
        over_reason = REASON_OVER_FILE_BYTES
        over_detail = f"larger than this channel's {max_file_bytes}-byte per-file limit"
    root: ApprovedRoot | None = None
    if within_root is not None:
        try:
            root = containing_root(path, within_root, scratch_root)
        except (OSError, ValueError):
            root = None
        if root is None:
            return Rejection(dest, REASON_SENSITIVE, "outside the approved workspace")
    data = read_admitted_file(dest, path, root, read_cap, over_reason, over_detail)
    if isinstance(data, Rejection):
        return data
    try:
        mime = sniff_raster_mime(data[:SNIFF_BYTES])
        if mime is None:
            return Rejection(dest, REASON_NOT_RASTER, "not a PNG, JPEG, GIF, WebP or BMP image")
        if _payload_is_flagged(data):
            return Rejection(
                dest, REASON_SENSITIVE, "the file failed outbound content security checks"
            )
        return OutboundFile(path=str(path), data=data, alt=alt, mime=mime)
    except (OSError, ValueError) as exc:
        # ValueError covers a path the OS refuses outright, e.g. an embedded NUL.
        logger.warning("outbound file %s could not be inspected: %s", path, exc)
        return Rejection(dest, REASON_UNREADABLE, "the file could not be read")


def read_admitted_file(
    dest: str,
    path: Path,
    root: ApprovedRoot | None,
    read_cap: int,
    over_reason: str,
    over_detail: str,
    opened_path_allowed: Callable[[str], bool] | None = None,
) -> bytes | Rejection:
    """The bytes of *path* if the single-file gate admits it, else a rejection.

    The admission and read half of :func:`_inspect`, for every caller that reads
    one local file an agent named: the Windows linked-ancestor screen, the leaf
    link check, ``is_sensitive_path``, the symlink and regular-file checks, then
    the descriptor-pinned read inside *root* (``None`` pins nothing), bounded by
    *read_cap*. A file over the cap is refused with *over_reason* and
    *over_detail*. *path* must already have passed :func:`local_path` and the
    caller's root lookup; nothing here checks what the bytes are.
    *opened_path_allowed*, when given, is asked of the opened descriptor's real
    path before any byte is read (``safe_read_file_bytes_nolink``).
    """
    try:
        # A linked ANCESTOR defeats local_destination's lexical UNC screen:
        # the destination is not itself UNC-shaped -- only the link's target
        # is -- and EVERY resolving call below is the probe. That includes
        # is_sensitive_path, whose candidate forms are built with
        # realpath()/resolve(), so this guard must run before it, not merely
        # before the is_symlink() lstat. Lives here, not in local_destination,
        # to keep that function's documented lexical-only contract intact.
        # Windows-only for the same reason as the UNC gate: on POSIX stat-ing
        # through a symlink is harmless. The shared screen rewrites a local
        # linked prefix to its vetted target and refuses UNC, device,
        # drive-relative and `..`-climbing targets. Every check below runs on
        # the REWRITTEN ``probe``, never through the link; ``path`` stays the
        # provenance the caller wrote. The pinned read still holds the bytes
        # to the approved root, so a junction leading out of it is refused
        # there. The reply matches the leaf case on purpose -- which ancestor
        # is a link is filesystem layout the caller supplied a path to guess
        # at.
        probe = path
        if os.name == "nt":
            screened = screen_windows_linked_ancestors(path)
            if screened is None:
                return Rejection(dest, REASON_SYMLINK, "symlinks are not uploaded")
            probe = screened
        # The LEAF gets the junction-aware check the walk deliberately
        # excludes. The all-platform is_symlink() refusal below is lstat-only
        # (junction-blind) and runs after is_sensitive_path, whose candidate
        # forms resolve the leaf too -- so on Windows the leaf must be
        # screened here, before the first resolving call. lstat-based, never
        # follows.
        if os.name == "nt" and is_link_or_junction(probe):
            return Rejection(dest, REASON_SYMLINK, "symlinks are not uploaded")
        if is_sensitive_path(str(probe)):
            return Rejection(dest, REASON_SENSITIVE, "reading this location is blocked")
        if probe.is_symlink():
            # Refused rather than resolved: the bytes below must come from the
            # inode this path names, not from wherever a link points now.
            return Rejection(dest, REASON_SYMLINK, "symlinks are not uploaded")
        if not probe.is_file():
            return Rejection(dest, REASON_MISSING, "no such file")
        try:
            # Pinned to the root that admitted the path, not to the authorized
            # cwd alone: a screenshot under the browser root must be contained
            # by THAT root at the descriptor, or a linked ancestor inside it
            # could hand over bytes from anywhere. The browser root's pin is
            # its canonical spelling, so the snapshot directory itself being a
            # link moves the file out of the pin rather than the pin to it.
            data = safe_read_file_bytes_nolink(
                str(probe),
                within_root=root.read_root if root is not None else None,
                within_root_is_canonical=root.read_root_is_canonical if root is not None else False,
                max_bytes=read_cap,
                opened_path_allowed=opened_path_allowed,
            )
        except FileTooLargeError:
            return Rejection(dest, over_reason, over_detail)
        if data is None:
            # Refused by the read gate: a hardlinked inode, a non-regular file, a
            # final-component swap since the checks above, or simply unreadable.
            return Rejection(dest, REASON_UNREADABLE, "the file could not be read safely")
        return data
    except (OSError, ValueError) as exc:
        # ValueError covers a path the OS refuses outright, e.g. an embedded NUL.
        logger.warning("outbound file %s could not be inspected: %s", path, exc)
        return Rejection(dest, REASON_UNREADABLE, "the file could not be read")


@dataclass(frozen=True)
class LocalRef:
    """One candidate local reference found in the text.

    "Candidate" is the point: this is what the SCAN can decide from the text alone
    -- span, destination, alt -- with nothing read from disk. Whether it can
    actually be sent needs a filesystem, and that belongs to
    :func:`extract_local_refs`.
    """

    #: Character span of the whole ``![alt](dest)`` markup.
    start: int
    end: int
    #: The destination as the reader resolved it: unescaped, and percent-decoded
    #: when it was wrapped in ``<...>``.
    dest: str
    #: The alt text, unescaped and stripped.
    alt: str


def iter_local_refs(text: str) -> list[LocalRef]:
    """Complete local image references not escaped or fenced, in order."""
    if not text:
        return []
    matches = list(iter_image_destinations(text))
    if not matches:
        return []
    reader = _MarkerReader(text, list(iter_fence_spans(text)))
    refs: list[LocalRef] = []
    for match, dest, consumed in matches:
        if reader.literal(match.start):
            continue  # escaped or fenced: literal text, not markup
        if not dest:
            continue  # malformed markup, or a `(` that belongs to prose
        if is_remote_destination(dest):
            continue  # remote or data URI: nothing local to upload
        refs.append(
            LocalRef(
                start=match.start,
                end=match.end + consumed,
                dest=dest,
                alt=unescape_md(match.alt).strip(),
            )
        )
    return refs


def open_ref_start(text: str) -> int | None:
    """Earliest unclosed image marker not escaped or fenced, else ``None``."""
    if not text:
        return None
    reader = _MarkerReader(text, list(iter_fence_spans(text)))
    parens: _ParenIndex | None = None
    # Every opener inside one label run closes where that run's first opener
    # closes (see _image_label), so the run is scanned once and its answer reused.
    run_end = -1
    close_end: int | None = None
    walked: tuple[int, str | None] | None = None
    for opener in re.finditer(r"!\[", text):
        start = opener.start()
        if start >= run_end:
            closed, run_end = _image_label(text, start)
            close_end = closed.end if closed is not None else None
        if reader.literal(start):
            continue  # escaped or fenced: literal text, not markup
        if close_end is None:
            return start  # label still arriving: no "](" landed yet
        if walked is None or walked[0] != close_end:
            if parens is None:
                parens = _ParenIndex(text)
            walked = (close_end, parens.walk(text, close_end)[0])
        if walked[1] is None:
            return start
    return None


def protected_ref_spans(text: str) -> list[tuple[int, int]]:
    """Complete and partial image spans that message splitting must preserve."""
    spans = [(ref.start, ref.end) for ref in iter_local_refs(text)]
    open_start = open_ref_start(text)
    if open_start is not None:
        # Unterminated: the construct owns the rest of the text.
        spans.append((open_start, len(text)))
    return sorted(spans)


def hide_local_refs(text: str) -> str:
    """*text* with every image reference cut out, reading no files.

    For a channel that streams a reply through in-place edits before sealing it: a
    live frame must not show ``![chart](/tmp/chart.png)`` markup the seal is about
    to replace with the picture, and it cannot afford extraction's filesystem work
    on every frame. Covers a half-arrived reference too, so a path cannot surface
    for one frame while its closing paren is still streaming.

    Deliberately more permissive than :func:`extract_local_refs`, which is safe in
    one direction only: a reference this hides but extraction then rejects reappears
    in the sealed message (rejections keep their markup) -- shown once, in the
    message that stays. The reverse would flash a path and vanish.
    """
    spans = protected_ref_spans(text)
    if not spans:
        return text
    return _apply_cuts(text, spans)


def hide_complete_local_refs(text: str) -> str:
    """*text* with only its complete image references cut out, reading no files.

    For the finished reply of a channel whose frames ran :func:`hide_local_refs`:
    nothing more arrives, so an opener that never closed (``news![1]``,
    ``![flow][fig1]``) is prose or malformed markup and stays as written, as it
    does for extraction.
    """
    return _apply_cuts(text, [(ref.start, ref.end) for ref in iter_local_refs(text)])


#: Extension per sniffed mime. Keyed on the SNIFF, never on the path's own
#: suffix: a shell script named ``.png`` is refused by extraction, and deriving
#: the sent name from the same answer keeps the two from disagreeing about one
#: file.
_MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
}

#: Multipart filenames are restricted before entering ``Content-Disposition``.
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def filename_passes_screen(name: str) -> bool:
    """Whether *name* passes the refusal gate: no credential, no flagged URL.

    The screen :func:`upload_filename` applies to the name it derives, shared so a
    channel that sends a file under its own basename (a document keeps its real
    extension, which the raster mapping here would rewrite) applies the same one.
    A safety decision: it judges in full whatever the owner's redaction setting.
    """
    return not refuses(name, lambda text: redact_credentials(redact_exfiltration_urls(text)[0])[0])


def upload_filename(file: "OutboundFile", index: int = 0) -> str:
    """Derive and re-scan a header-safe filename from an untrusted path.

    The path came out of LLM-authored reply text and the name is metadata the
    platform echoes back, so only a sanitized basename survives, the extension
    follows the sniffed mime, and the RESULT is re-scanned — a name that still
    looks like a credential or a beacon URL after sanitizing is replaced outright
    rather than sent.

    Shared because every uploading channel needs the same answer to "what
    filename is safe in a Content-Disposition header", and two answers is one too
    many. *index* disambiguates the fallback when a path yields no usable stem.
    """
    ext = _MIME_EXT.get(file.mime or "", "bin")
    stem = _UNSAFE_FILENAME_RE.sub("_", Path(file.path or "").name).lstrip(".")
    stem = stem[: -len(Path(stem).suffix)] if Path(stem).suffix else stem
    stem = stem.strip("._")[:64]
    name = f"{stem or f'image_{index}'}.{ext}"
    return name if filename_passes_screen(name) else f"image_{index}.{ext}"


def extract_local_refs(
    text: str,
    *,
    limits: ExtractLimits | None = None,
    within_root: str | None = None,
    scratch_root: str = "",
) -> ExtractResult:
    """Pull local raster references out of *text* for a transport to upload.

    Returns the text to send, the files to send with it, and a reason for every
    reference that could not be sent. Never raises: the reply must go out even if
    every reference in it turns out to be unusable.

    *scratch_root* is the session's own ``$KIROCREW_SCRATCH`` directory, admitted
    beside *within_root* only as :func:`session_scratch_root` allows; empty adds
    nothing.
    """
    lim = limits or ExtractLimits()
    refs = iter_local_refs(text)
    if not refs:
        return ExtractResult(rewritten_text=text or "")

    files: list[OutboundFile] = []
    rejections: list[Rejection] = []
    cuts: list[tuple[int, int]] = []
    considered = 0
    over_cap = 0
    total_bytes = 0

    for ref in refs:
        if considered >= lim.max_files:
            over_cap += 1
            continue
        considered += 1
        dest = ref.dest
        path = local_destination(dest)
        if path is None:
            rejections.append(
                Rejection(dest, REASON_NOT_ABSOLUTE, "only absolute paths can be uploaded")
            )
            continue
        outcome = _inspect(
            dest,
            path,
            ref.alt,
            lim.max_total_bytes - total_bytes,
            lim.max_file_bytes,
            within_root,
            scratch_root,
        )
        if isinstance(outcome, Rejection):
            # A rejected reference keeps its markup, so the path stays visible.
            rejections.append(outcome)
            continue
        files.append(outcome)
        total_bytes += outcome.size_bytes
        cuts.append((ref.start, ref.end))

    if over_cap:
        rejections.append(
            Rejection(
                "",
                REASON_OVER_FILE_CAP,
                f"{over_cap} more file reference(s) not sent — "
                f"limit {lim.max_files} per message",
            )
        )
    return ExtractResult(rewritten_text=_apply_cuts(text, cuts), files=files, rejections=rejections)


def _apply_cuts(text: str, cuts: list[tuple[int, int]]) -> str:
    """Remove *cuts* from *text*, dropping any line they leave empty.

    Line-by-line rather than a straight slice-and-join so a line that held
    nothing but an extracted image disappears instead of leaving a blank one
    behind. A line whose remainder still has content keeps that remainder
    verbatim -- trailing whitespace included, because a markdown line's trailing
    spaces can be an authored hard break.

    Dropping a whole line also consumes ONE adjacent blank line when the line sat
    between blanks (the usual shape: prose, blank, image, blank, prose). Without
    that, removing the image leaves the two surrounding blanks adjacent and the
    reply gains a blank line the author never wrote. At most one blank goes per
    dropped line, so a deliberately wide gap keeps its width.
    """
    if not cuts:
        return text
    # The union of the cuts as disjoint ordered spans, walked with one pointer, so
    # each line visits only the spans that reach it.
    merged: list[list[int]] = []
    for cut_start, cut_end in sorted(cuts):
        if merged and cut_start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], cut_end)
        else:
            merged.append([cut_start, cut_end])
    first = 0
    kept: list[str] = []
    squeeze = False
    pos = 0
    for line in text.split("\n"):
        start = pos
        end = start + len(line)
        pos = end + 1
        pieces: list[str] = []
        cursor = start
        touched = False
        while first < len(merged) and merged[first][1] <= start:
            first += 1
        k = first
        while k < len(merged) and merged[k][0] < end:
            cut_start, cut_end = merged[k]
            k += 1
            if cut_end <= start:
                continue
            touched = True
            if cut_start > cursor:
                pieces.append(text[cursor:cut_start])
            cursor = max(cursor, min(cut_end, end))
        pieces.append(text[cursor:end])
        remainder = "".join(pieces)
        if touched and not remainder.strip() and line.strip():
            squeeze = True  # the markup WAS the whole line -- drop the blank it left
            continue
        if squeeze and not remainder.strip() and (not kept or not kept[-1].strip()):
            squeeze = False
            continue
        squeeze = False
        kept.append(remainder)
    if squeeze and kept and not kept[-1].strip():
        # The dropped line was last, so its leading blank is now a trailing one.
        kept.pop()
    return "\n".join(kept)


async def extract_local_refs_off_loop(
    text: str,
    *,
    within_root: str,
    limits: ExtractLimits | None = None,
    scratch_root: str = "",
) -> ExtractResult:
    """Async form of :func:`extract_local_refs`, run off the event loop.

    The channel send paths that will call this are async, and extraction stats
    and opens up to :attr:`ExtractLimits.max_files` files. On the gateway's one
    loop that freezes every other session for the duration, so an async caller
    MUST use this rather than calling :func:`extract_local_refs` directly.

    ``asyncio.to_thread`` rather than the shared subprocess executor, matching
    :func:`kiro_crew.image_artifacts.register_images_off_loop`: that pool is
    reserved for subprocess and PTY teardown, whose workers have to stay free to
    recover a wedged kernel resource, and this work is short and
    filesystem-bound with no reason to queue behind it.
    """
    return await asyncio.to_thread(
        extract_local_refs,
        text,
        limits=limits,
        within_root=within_root,
        scratch_root=scratch_root,
    )
