"""Fence-safe markdown splitting, shared by every messaging channel.

One engine, so a fix made here reaches every channel that splits through it.

Three properties make it safe for the shared path:

**Prefix stability (the streaming contract).** Splitting is greedy
left-to-right and every cut depends only on the text BEFORE it, so re-splitting
a longer prefix of the same stream reproduces every chunk except the last one
byte-for-byte. A streaming caller can therefore send each sealed chunk as it
appears and keep only the final chunk as a live buffer.

**Real fence grammar, not backtick parity.** Counting ``` occurrences misreads
a ``` line inside a ````diff block as a closer and then inverts the open/closed
state for the rest of the message. Here an opener is up to three spaces of
indent plus a run of at least three backticks or tildes, a closer is a run of
the SAME character at least as long with nothing else on the line, and
everything between them is opaque content.

**Self-contained chunks.** A cut inside a fence seals the chunk with a
synthetic closer and reopens the next chunk with the original opener line —
info string and indent included — so ```` ```python ```` survives the split as
```` ```python ````. The FINAL chunk is left open on purpose: callers own final
presentation, and a streaming caller still holds it as a live buffer.

A hard cut is where those properties meet: it splits one line across a chunk
boundary, so both halves start a rendered line and the cut is pulled back until
neither invents a fence. Some fragments admit no such cut — every candidate
lands immediately before indent or a fence character, as in a bare ``` line or
a long backtick run in prose. Those are not cut at all: the line is placed
WHOLE, in a chunk holding it and nothing else, whenever the LINE ITSELF is no
longer than ``limit``. Eligibility deliberately ignores the fence scaffolding
that chunk needs, so the chunk carries its reopener line and synthetic closer on
top of ``limit`` and may pass it by exactly that much; a chunk with no
scaffolding to carry stays within ``limit``. Counting the scaffolding in instead
would refuse a line that fits ``limit`` on its own and cut it into a fence
delimiter its source never contained, which is the worse of the two costs. Only
a line longer than the full ``limit`` cannot be placed that way, and there the
widest prefix-clean cut is taken, so the deferred remainder can still open or
close a fence the source line does not. That residue belongs to the same
degradation regime as a budget too small to hold a line's fence scaffolding:
forward progress and termination come first.

Which of those three a line takes is decided from the line and ``limit`` alone,
before any of the budget arithmetic — remaining room, the reserved closer, what
the chunk already holds — gets a say. So the dirty cut of the third tier is
reachable only through the ``else`` of ``len(line) <= limit``, whatever that
arithmetic works out to. Eligibility written as a guard along one arithmetic
path is what made this ladder bypassable at budgets a fence's scaffolding
consumes whole, and an exhaustive small-space oracle in the tests pins the
property rather than the instances.

Outside a fence a hard cut that would end inside a link, ``[label](url)``, moves
back to its ``[`` when that keeps a quarter of the chunk and the cut there is
clean: each chunk is posted on its own, so neither half of a torn link would
read as one. A cut inside a bare url moves back to its first character the same way,
because every platform links one by itself and the head left behind would be a
working link to the wrong page.

Byte-capped platforms wrap the character splitter with
:func:`split_markdown_bytes`, which measures the produced chunks and shrinks the
character budget until they fit. Still out of scope for callers to wrap: pipe
table conversion, rendered-length budgeting for channels that inflate the
source, and UTF-16 length limits.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from kiro_crew.messaging.display_safety import (
    DISPLAY_MARKUP,
    FURTHER_READINGS,
    LINK_READINGS,
    canonicalize_display,
    holds_a_link_opener,
    joins_to_a_credential,
    outside_redaction_tags,
    redact_for_display,
)
from kiro_crew.messaging.graphemes import joins_previous

__all__ = [
    "split_markdown_safe",
    "split_markdown_safe_with_tier",
    "split_markdown_bytes",
    "chunk_utf8_bytes",
    "repaired_for_delivery",
    "bounded_for_delivery",
    "iter_fence_spans",
    "close_open_fence",
    "cut_head_fence_safe",
    "cut_tail_fence_safe",
    "rewrite_outside_fences",
    "iter_fence_lines",
    "rebalance_fenced_cuts",
    "fence_line_safe_offset",
    "truncate_utf8",
    "FENCE_OUTSIDE",
    "FENCE_OPEN",
    "FENCE_BODY",
    "FENCE_CLOSE",
]

#: Per-line fence roles yielded by :func:`iter_fence_lines`. Named rather than
#: booleans because a caller distinguishes four cases, not two: outside a fence,
#: the opener, content, and the closer.
FENCE_OUTSIDE = "outside"
FENCE_OPEN = "open"
FENCE_BODY = "body"
FENCE_CLOSE = "close"

# How many times :func:`split_markdown_bytes` may shrink its character budget
# before falling back to byte slicing. Each round strictly reduces the budget,
# so this only bounds the work: the ratio step converges in two or three rounds
# even for all-4-byte input, and the extra headroom absorbs a document whose
# heavy characters are unevenly distributed.
_BYTE_SHRINK_ROUNDS = 6

# Below this the character budget is too small for the fence ladder to make
# meaningful cuts, so shrinking further just degrades every chunk. The byte
# slicer takes over instead.
_MIN_BYTE_SHRINK_LIMIT = 16


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate *text* to at most *max_bytes* UTF-8 bytes without splitting a
    code point.

    The exact guard for a channel whose wire limit is denominated in BYTES. A
    reply can sit under a CHARACTER cap and still be over the byte cap — one CJK
    character is three bytes and an emoji four — and a platform that refuses the
    oversize send gives the user nothing at all, so this is the last thing
    between an authored answer and a rejected frame.

    ``errors="ignore"`` on the decode is what drops a trailing partial sequence
    rather than raising, so the cut lands on the largest whole-code-point prefix
    that fits. A non-positive *max_bytes* disables the guard and returns *text*
    unchanged, matching :func:`split_markdown_safe`'s treatment of a non-positive
    ``limit``: a caller with no budget to enforce must not lose its whole message
    to a zero.

    This TRUNCATES, and therefore loses the tail: it is a backstop, not a
    delivery strategy. A caller with more text than one message may hold splits
    first — ``split_markdown_safe`` against a byte-safe character budget, which
    a byte-capped channel derives as ``<its byte budget> // 4`` so the character
    splitter is byte-safe in the worst case — and reaches this only for a chunk
    that still does not fit.
    """
    if max_bytes <= 0:
        return text
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


# An opener is <=3 spaces of indent + a run of >=3 backticks/tildes + an info
# string. A backtick fence's info string may not contain a backtick (otherwise
# ``` `` x `` ``` would open a block); a tilde fence's may contain anything.
_BACKTICK_OPEN_RE = re.compile(r"^ {0,3}(`{3,})[^`]*$")
_TILDE_OPEN_RE = re.compile(r"^ {0,3}(~{3,}).*$")
# A closer carries nothing but its own run (trailing whitespace is allowed).
_CLOSE_RE = re.compile(r"^ {0,3}((?:`{3,})|(?:~{3,}))[ \t]*$")

# Every delimiter line starts with indent or the run itself, so a rendered line
# opening with any other character can never be one — the test a hard cut applies
# to the remainder it defers.
_DELIM_LEAD = frozenset(" `~")

# A line starting like this may open a fence, and the rest of it is an info string.
_OPENER_LEAD = re.compile(r" {0,3}(?:`{3}|~{3})")

# A link cut short: ``[label``, ``[label](`` or ``[label](url``, the url holding any
# parenthesis pair it has closed. A label with a bracket of its own is not read.
_OPEN_LINK = re.compile(r"\[[^\[\]]*(?:\]\((?:[^()]|\([^()]*\))*(?:\([^()]*)?)?\Z")

# The start of a bare url a platform links by itself: a scheme or ``www.`` that does not
# continue a word.
_BARE_URL_START = re.compile(r"(?<![A-Za-z0-9])(?:https?://|www\.)", re.IGNORECASE)
_BARE_URL_SCHEMES = ("https://", "http://", "www.")
_BARE_URL_SCHEME_MAX = max(map(len, _BARE_URL_SCHEMES))
# Characters a url carries inside itself, so a scheme after one (``https://www.``,
# ``?to=https://``) belongs to the url already open rather than starting one.
_URL_INNER_CHARS = frozenset("/=?&.:#%@+~-_!$*")


# Characters a GFM separator row may contain (``| --- |``, ``|:--|--:|``).
_TABLE_SEP_CHARS = set("-:| \t")


@dataclass(frozen=True)
class _Fence:
    """The fence open at some position in the source."""

    char: str  # "`" or "~"
    length: int  # backtick/tilde run length of the OPENER
    opener: str  # the verbatim opener line (no line ending), reused to reopen

    @property
    def closer(self) -> str:
        """A synthetic closer for this fence: same char, matching length."""
        return self.char * self.length

    @property
    def seal_cost(self) -> int:
        """Capacity to hold back so the synthetic closer always fits.

        ``+1`` for the newline that must precede it — reserved unconditionally
        because a hard cut can land mid-line, where the chunk does not already
        end in one. Held back everywhere a line is accumulated or cut; the
        whole-line placement in ``split_markdown_safe`` deliberately does not,
        which is why that one chunk can pass ``limit`` by this much.
        """
        return self.length + 1


#: One unit of work: a text fragment, the full logical line it came from, and
#: whether it ends that line. Fence state advances only on a TERMINATED line's
#: tail, so neither a line hard-cut across chunks nor a last line still arriving
#: can flip the state halfway through itself.
_Frag = tuple[str, str, bool]

#: Any whitespace run. A cut consumes the run it lands on -- the character
#: splitter trims it when it seals, and a platform drops it when it renders the
#: message either way -- so the form with EVERY run gone is what some cut could
#: produce. Used only by the repair, never to decide whether one is needed.
_WHITESPACE_RUN = re.compile(r"\s+")

#: How many budgets below the caller's own are tried one at a time before the
#: walk starts doubling its step. Bounded because each probe cuts the whole text
#: and grades the pieces under every rendering that can read them differently:
#: four whole-text readings when the text holds no ``](`` (the canonical form and
#: the plain fallback, joined and piece by piece) and ten when it holds one. A
#: full walk is 133 probes at a 4,000-character budget and 135 at 16,000, the
#: largest a channel passes, and one redacting split runs at most two walks. The
#: worst case is therefore at most 2,700 whole-text readings, and its cost grows
#: linearly with the text's length.
_DENSE_PROBES = 128


#: The renderings a delivered sequence is graded under: the canonical form and
#: every further reading. One tuple, so the seam grade and every repair step
#: judge text by the same set and a refusal made under one reading cannot be
#: answered by a repair graded under another.
_RENDERINGS: tuple[Callable[[str], str], ...] = (canonicalize_display, *FURTHER_READINGS)


def _renderings_of(text: str) -> tuple[Callable[[str], str], ...]:
    """The renderings under which *text* can read differently.

    Every rendering where *text* holds a ``](``; every rendering but the three
    link readings where it holds none, since those equal the canonical form
    there (:func:`~kiro_crew.messaging.display_safety.holds_a_link_opener`) and
    grading them would scan the canonical reading three times more and find
    nothing new. Choosing by the text keeps the grade's answer identical either
    way: the readings dropped are duplicates of one that is kept.
    """
    if holds_a_link_opener(text):
        return _RENDERINGS
    return tuple(render for render in _RENDERINGS if render not in LINK_READINGS)


def _rejoins_a_key(chunks: list[str], redactor: Callable[[str], str]) -> bool:
    """Does the delivered sequence show a key that the text on its own does not?

    Graded on the RENDERED SEQUENCE, not the characters as stored. A platform
    drops the whitespace at a message's edges, so the last visible character of
    one message sits against the first visible character of the next: neither a
    trailing newline nor a trailing space separates anything once the two are on
    screen. Stripping every chunk's edges before the grade is what makes this
    predicate see what a reader sees, and it is the difference between the two
    splitters -- the character one trims the whitespace itself when it seals,
    while the byte one is lossless and carries the run into the chunk, where the
    client drops it anyway.

    The whole sequence at once, not boundary by boundary, because a key needs no
    more than a narrow budget to span three chunks. Split ``AKIA``-then-sixteen
    over four chunks and every neighbouring pair holds a fragment that matches
    nothing, while the screen holds the key whole; the same gap swallows a chunk
    that renders to nothing at all, which the lossless byte splitter can place
    between the two halves. A fragment is only ever part of a key, so no pair of
    neighbours can be asked about it -- the reading that sees it is the sequence.

    Both readings
    :func:`~kiro_crew.messaging.display_safety.joins_to_a_credential` names are
    kept, for the reasons it gives: canonicalising the join is the wider reading
    for runs of delimiters, and canonicalising each side first is the wider one
    wherever rendering DROPS text, as a link does to its target. Either one
    finding something refuses the cut. Its further readings are taken both ways
    too: a hard cut can open a chunk with a heading marker the whole text held
    mid-line, and a client that drops the marker then joins a field name closing
    the chunk above to the assignment the marker kept apart in every scan of the
    bytes.

    Scanning each reading ONCE is what keeps the search affordable, and it is
    sound because the caller redacts the whole text before cutting it: that text
    is a fixed point of this same scan, so anything found here is produced by
    delivering it in pieces and by nothing else. The renderings are chosen by the
    JOINED rendered sequence, under which every piece is a substring: without a
    ``](`` in it no piece holds one either, the three link readings equal the
    canonical form on the join and on every piece, and only the canonical form
    and the plain fallback are scanned.
    """
    if len(chunks) < 2:
        return False
    rendered = [chunk.strip() for chunk in chunks]
    joined = "".join(rendered)
    readings = (
        reading
        for render in _renderings_of(joined)
        for reading in (render(joined), "".join(render(part) for part in rendered))
    )
    return any(redactor(reading) != reading for reading in readings)


def _collapses_to_a_key(text: str, redactor: Callable[[str], str]) -> bool:
    """Does *text* read as a key once its whitespace goes?"""
    bare = _WHITESPACE_RUN.sub("", text)
    return redactor(bare) != bare


def _collapse_reads_as_a_key(text: str, redactor: Callable[[str], str]) -> bool:
    """Does *text* read as a key once RENDERED and then collapsed, under any reading?

    The reading a caller re-cutting this text is exposed to, and the one
    :func:`_made_collapse_clean` guarantees against. Wider than
    :func:`_collapses_to_a_key`, which asks about the characters as stored: a key
    written inside code spans is assembled by the rendering first and only then by
    removing the break, so a gate that skips the canonical step passes text whose
    collapse still holds a key.

    Every rendering :func:`_rejoins_a_key` grades under is asked, not the canonical
    form alone. The canonical grammar collapses a link whose url holds a
    parenthesis to its label, and a key inside that url leaves the canonical
    collapse with it while the narrower link grammar keeps the url as text and
    joins the key across its ``~~`` pair. A collapse check that reads only the
    canonical form calls such text clean, so a repair judged by it hands the source
    back unchanged and the seam that refused the cut is delivered as it was. Text
    holding no ``](`` has no such link, and there the link readings are the
    canonical form, so only that and the plain fallback are collapsed.
    """
    return any(_collapses_to_a_key(render(text), redactor) for render in _renderings_of(text))


def _made_collapse_clean(text: str, redactor: Callable[[str], str]) -> str:
    """*text*, or a form of it whose COLLAPSE holds no key.

    The guarantee a caller that cuts this module's answer again depends on, as far
    as whitespace carries it: removing a boundary's whitespace is what a cut does to
    bring two characters together, and no substring of a clean collapse holds a key
    either, so a text whose collapse reads clean under every reading cannot hand a
    later cut a key the whitespace alone was hiding. What a cut can do besides is
    open a piece with a construct the whole text held mid-line, a heading marker a
    reading drops at a line start being the case in hand; that is judged where the
    pieces exist, by :func:`repaired_for_delivery` grading the caller's own re-cut.

    Three steps, least destructive first. Text whose collapse is already clean is
    returned unchanged, which is every reply that holds no credential at all and
    costs one scan. Next the canonical form is redacted, which is
    :func:`~kiro_crew.messaging.display_safety.redact_for_display`'s own
    one-directional trade and reaches a key that only the rendering assembles.

    Only where that still collapses into a key is whitespace given up, and only the
    whitespace of the SPAN that hides it: the canonical form's smallest span that
    collapses into a key is found the same way the literal reading finds one, closed
    up, and redacted. Everything outside that span keeps its breaks and its markup,
    so a long reply carrying such a key is not flattened to protect one span of it.

    Every form built here is rendered and closed up OUTSIDE the redaction tags an
    upstream stage wrote: a tag is an atom, so the canonical pass may not read its
    ``]`` beside a ``(`` as a link, and the whitespace collapse may not take the
    one space that makes it match the tag shape. The collapse checks still read
    the whole text, tags included, as a reader does.
    """
    if not _collapse_reads_as_a_key(text, redactor):
        return text
    shown = outside_redaction_tags(text, canonicalize_display)
    canonical = redact_for_display(shown, redactor)[0]
    if not _collapse_reads_as_a_key(canonical, redactor):
        return canonical
    narrowed = _redact_only_the_rejoined_span(shown, redactor)
    if narrowed is not None and not _collapse_reads_as_a_key(narrowed, redactor):
        return narrowed
    closed = outside_redaction_tags(shown, lambda span: _WHITESPACE_RUN.sub("", span))
    return redact_for_display(closed, redactor)[0]


def _flattened_for_any_cut(text: str, redactor: Callable[[str], str]) -> str:
    """*text* in the one form no cut of it can render into a key.

    The last resort behind :func:`repaired_for_delivery`, reached when every
    narrower repair still rejoins a key across the caller's own re-cut. Outside
    every redactor-owned tag, links are collapsed to their labels, so every url
    goes; every markup character and heading marker goes, so no reading has a
    delimiter, a link, a code span or a heading to consume; every whitespace run
    goes, so no seam has a break to drop; and the result is redacted under every
    reading. A span of the tag shape is kept whoever wrote it; the shape admits
    nothing a reading acts on, so a lookalike holding markup, a heading marker or
    other whitespace is ordinary text. Each reading is then the identity on every
    substring of what remains, apart from a tag's own ``]`` beside a ``(``, which
    the final redaction scans as a reader would and which shows only the tag's own
    text, so the sequence any cutter delivers reads exactly as the whole does, and
    the whole reads clean. A reply reaching this step keeps its words and its
    redactor-owned tags and loses everything else, which is the trade the seam
    grade declines to make silently. A tag is kept byte for byte, its one space
    included: with the space gone it would match the tag shape nowhere, so the
    next markup strip would take its brackets and the delivered text would count
    one tag fewer than it shows.
    """
    shown = outside_redaction_tags(text, canonicalize_display)
    bare = outside_redaction_tags(
        shown,
        lambda span: _WHITESPACE_RUN.sub("", DISPLAY_MARKUP.sub("", span).replace("#", "")),
    )
    return redact_for_display(bare, redactor)[0]


def _span_whose_whitespace_hides_a_key(
    text: str, redactor: Callable[[str], str]
) -> tuple[int, int] | None:
    """The smallest span of *text* that still reads as a key once collapsed.

    Found by SHRINKING, not by a window of characters guessed to be near a key.
    A span known to collapse into a key is trimmed from each end by half its
    width, the trim kept whenever what remains still collapses into one, and the
    step halved when neither end can give ground. What that converges on is a span
    no half-step shorter at either end, which holds one key and little else.

    Shrinking is what keeps the repair honest when a message carries TWO keys. The
    region between them collapses into a key only because the keys do, so a span
    bracketing both also brackets the prose between them, and closing that up
    would destroy paragraphs the credentials have nothing to do with. One key at a
    time, each in its own span, leaves the text between untouched.

    A span chosen from a hand-written character set instead would stop at the first
    character the set does not know, which is the objection
    :func:`~kiro_crew.messaging.display_safety.joins_to_a_credential` makes to
    windows: the scan then runs on text the key's prefix was never inside.

    ``None`` when nothing is hidden, which is the whole point of asking.
    """
    if not _collapses_to_a_key(text, redactor):
        return None
    low, high = 0, len(text)
    step = (high - low) // 2
    while step > 0:
        if low + step < high and _collapses_to_a_key(text[low + step : high], redactor):
            low += step
        elif high - step > low and _collapses_to_a_key(text[low : high - step], redactor):
            high -= step
        else:
            step //= 2
    return low, high


def _redact_only_the_rejoined_span(text: str, redactor: Callable[[str], str]) -> str | None:
    """*text* with only the key-hiding spans closed up and redacted, or ``None``.

    The least destructive repair: the whitespace INSIDE a span that reads as a key
    is what gets removed, which makes that key contiguous and lets the ordinary
    redaction take it. Every other space, every line break and all the markup of
    the message survive, so a long reply keeps its shape and loses the credential
    rather than its formatting.

    It makes a promise to callers, and keeps it by test rather than by assertion:
    the loop returns only once the form with EVERY run removed reads clean, so a
    caller that cuts these chunks again under its own platform limit cannot
    uncover a key at a boundary this module never chose. ``None`` says the repair
    cannot make that promise -- the case being a key that only the canonical
    reading sees, which collapsing whitespace does not assemble and so no span of
    the literal text names.

    One span per pass, so a message carrying two keys keeps the prose between
    them: each pass closes up one key's own span and redacts, and the next pass
    starts from the result.

    The pass count is capped at :data:`_DENSE_PROBES`, for the same reason the
    budget search is: each pass costs a logarithmic number of whole-text redaction
    passes, so a reply whose every line break splits a key-shaped token would cost
    thousands of them and the send would never finish. Past the cap the answer is
    ``None``, which is not a failure -- the caller's own last resort is to decline
    to cut, which gives up nothing at all.
    """
    repaired = text
    for _ in range(min(len(_WHITESPACE_RUN.findall(text)) + 1, _DENSE_PROBES)):
        span = _span_whose_whitespace_hides_a_key(repaired, redactor)
        if span is None:
            return repaired if not _collapse_reads_as_a_key(repaired, redactor) else None
        start, end = span
        closed = repaired[:start] + _WHITESPACE_RUN.sub("", repaired[start:end]) + repaired[end:]
        if closed == repaired:
            return None
        repaired = redact_for_display(closed, redactor)[0]
    return None


def repaired_for_delivery(
    source: str,
    pieces: list[str],
    redactor: Callable[[str], str],
    cut: Callable[[str], list[str]],
) -> str | None:
    """``None`` when *pieces* are safe to deliver one message each, else a repair.

    For a caller that cuts *source* into *pieces* AFTER this module graded it. A
    fixed-width slice of an oversized chunk is a boundary nothing graded, and each
    slice is posted as its own message, so the seam the splitter closed reopens at
    the very last step. Grading the sequence here means the caller does not have to
    know how the grade works, only that it has one to run.

    ``source`` is the text the pieces were cut FROM, and the repair is made on it.
    A repair rebuilt from ``"".join(pieces)`` would not be the reply: sealing a
    chunk outside a fence trims the whitespace that ended it, so the join deletes a
    break at every seam, and a fence spanning a seam contributes its synthetic
    closer and the next piece's reopener, which meet as one longer delimiter run
    that reads as a new fence. The pieces are therefore GRADED and never
    reassembled -- every caller of this function still holds what it cut.

    ``cut`` is the rule the caller will cut the repair by, and passing it is what
    makes the answer a guarantee rather than a hope: each candidate repair is cut by
    that rule and the pieces graded by :func:`_rejoins_a_key`, the same predicate
    under the same readings that refused the caller's pieces, so whatever reading
    made the cut refuse is the reading the repair is judged by. A repair judged by a
    narrower reading can pass text the grade refused: a heading marker the source
    holds mid-line opens a piece once a cut lands before it, and only the reading of
    THAT piece drops it and joins the field name closing the piece above to its
    assignment. The candidates are tried least destructive first, and the first
    whose pieces read clean is returned. Every delivery path passes its cutter,
    because only that cutter can expose constructs at a new line or message edge.

    The candidates, in order: the span that reads as a key closed up and redacted,
    keeping every other space, break and markup in the message; the canonical form
    redacted and made a collapse fixed point by :func:`_made_collapse_clean`, which
    is :func:`~kiro_crew.messaging.display_safety.redact_for_display`'s own
    one-directional trade of markup for a credential; and, when the caller's cut
    still rejoins a key across either, :func:`_flattened_for_any_cut`, which no cut
    can render into a key. That last step is bounded and never declines: a caller
    bounding to a hard transport cap cannot accept an unsplit answer, so the repair
    gives up the reply's shape rather than its budget.
    """
    if not _rejoins_a_key(pieces, redactor):
        return None

    def reads_clean(candidate: str) -> bool:
        return not _rejoins_a_key(cut(candidate), redactor)

    for repair in (_redact_only_the_rejoined_span, _made_collapse_clean):
        candidate = repair(source, redactor)
        if candidate is not None and reads_clean(candidate):
            return candidate
    return _flattened_for_any_cut(source, redactor)


def offset_clear_of_a_sent_tail(
    sent_tail: str, remainder: str, redactor: Callable[[str], str]
) -> int:
    """Smallest offset into *remainder* whose suffix completes no key after *sent_tail*.

    ``0`` when the pair is already clean, which is the common answer. Otherwise the
    offset covers exactly the leading characters of *remainder* that finish a
    credential begun in text ALREADY DELIVERED, and everything from it onward is
    the reply as written.

    A streaming caller cannot grade this at the moment it seals. It seals a chunk
    whose tail is a credential PREFIX -- matching nothing, so every scan passes it
    -- and the characters completing the key arrive afterwards. The sealed message
    cannot be recalled, so the only side still open to repair is the one not yet
    sent, and the honest repair is to give up the span that completes the key while
    keeping every character after it.

    Candidates step back EXPONENTIALLY, the same bound
    :func:`~kiro_crew.messaging.display_safety.safe_split_offset` takes and for the
    same reason: the smallest clearing offset is not needed, only a clearing one,
    and each candidate costs a redaction pass over attacker-influenced text.
    ``len(remainder)`` is the last candidate, which gives up the remainder rather
    than delivering a key across the seam.
    """
    if not sent_tail or not remainder:
        return 0
    head = sent_tail.rstrip()
    if not joins_to_a_credential(head, remainder.lstrip(), redactor):
        return 0
    offset = 1
    while offset < len(remainder):
        if not joins_to_a_credential(head, remainder[offset:].lstrip(), redactor):
            return offset
        offset *= 2
    return len(remainder)


def bounded_for_delivery(
    chunks: list[str],
    budget: int,
    redactor: Callable[[str], str],
    cut: Callable[[str, int], list[str]] | None = None,
) -> list[str]:
    """*chunks*, each graded once more and cut back inside *budget* if it repairs.

    Every caller whose transport CAPS what it accepts needs this, and the reason is
    :func:`_cut_where_no_key_rejoins`'s last step: when no budget cuts without
    rejoining a key the splitter declines to cut and answers with the text whole,
    which is fail-closed but is one chunk over the caller's budget. A transport that
    truncates a larger payload would drop the tail of that answer with no notice,
    and the truncation happens AFTER every scan, so nothing sees it.

    Each chunk is bounded and graded ON ITS OWN, and a chunk that repairs is the
    repair's subject, because a chunk is a string this function holds while the
    sequence's concatenation is not the reply -- the seam whitespace is already
    trimmed out of it. The boundaries BETWEEN the chunks handed in are the
    splitter's own, graded where the whole source was still available; the ones
    created here are the new slices inside a chunk, which is exactly what each
    chunk's own grade sees.

    Re-cutting the repair needs no redactor and must not take one: the repair is only
    returned once THIS cutter's pieces of it read clean under every reading the grade
    scans, so the cut taken here is the cut already graded, while a credential-aware
    cut could decline to cut again and leave the budget unmet. ``cut`` defaults to
    the character splitter; a byte-capped transport passes :func:`chunk_utf8_bytes`.

    The budget is applied BEFORE the grade, not after, and that order is the whole
    point. The splitter's fail-closed answer is a list of ONE chunk, and a
    one-element list holds no boundary, so a grade asked about it answers that
    nothing rejoins and the oversized chunk travels on unbounded -- the exact case
    this function exists for. Cutting to the budget first makes the grade see the
    sequence the transport will really deliver, so a key across one of those new
    boundaries is found and repaired. A chunk already inside the budget is returned
    unchanged by its own cutter, so the pass costs nothing.
    """
    cutter = cut if cut is not None else split_markdown_safe

    def bounded(text: str) -> list[str]:
        return cutter(text, budget) or [text]

    delivered: list[str] = []
    for chunk in chunks:
        pieces = bounded(chunk)
        repaired = repaired_for_delivery(chunk, pieces, redactor, bounded)
        if repaired is not None:
            pieces = bounded(repaired)
        delivered.extend(pieces)
    return delivered


def _under_a_safe_budget(
    cut: Callable[[str, int], list[str]],
    text: str,
    budget: int,
    redactor: Callable[[str], str],
    floor: int = 0,
) -> list[str] | None:
    """Chunks of *text* whose every boundary is clean, or ``None`` if no budget is.

    Moves the CUT rather than the text, which costs nothing: every character is
    still delivered, fences still reopen, and a key that straddles no boundary
    travels whole inside one chunk -- where the space or newline between its
    halves is on screen, which is the same reading the scanner already accepts
    when it passes such text.

    Budgets step back ONE AT A TIME for the first :data:`_DENSE_PROBES`, then
    exponentially, and each candidate is verified rather than assumed. The dense
    prefix is what stops a safe budget a few bytes below the caller's from being
    stepped over: an exponential walk alone jumps from 4 to 8 to 16, so a budget
    clean at 6950 sits unseen between samples at 6968 and 6936 and the text goes
    to the last resort with a safe cut available. The exponential tail keeps the
    reach, because text needing a much smaller budget must still be found without
    a probe per byte -- a scan of every budget grades the whole text once per
    budget, which at this module's message sizes is minutes rather than
    milliseconds.

    ``floor`` is the smallest budget worth trying -- below the caller's ``reserve``
    the splitter returns the text whole, which is not a safe answer but an unsplit
    one, and the caller would cut it again under its own limit.
    """
    room, step = budget, 0
    while room > floor:
        chunks = cut(text, room)
        if not _rejoins_a_key(chunks, redactor):
            return chunks
        step = step + 1 if step < _DENSE_PROBES else step * 2
        room = budget - step
    return None


def _cut_where_no_key_rejoins(
    cut: Callable[[str, int], list[str]],
    text: str,
    budget: int,
    redactor: Callable[[str], str],
    floor: int = 0,
) -> list[str]:
    """Cut *text* so that no boundary hands the reader a key neither chunk holds.

    Four steps, cheapest and least destructive first:

    1. redact against the rendered form, which closes a cut landing mid-line, and
       establish the COLLAPSE guarantee on that text through
       :func:`_made_collapse_clean`, so every chunk returned below holds no key
       under any later cut and a caller re-cutting one needs no second grade;
    2. search for a budget whose boundaries are all clean, which keeps every
       character and every break;
    3. if none is, close up and redact only the span that reads as a key, which
       keeps every other space, break and markup in the message;
    4. if no span names it either, DO NOT CUT. The text goes back whole.

    Each repair is graded by the same search that rejected the text, because a
    repair returned without a grade is a repair nobody checked.

    Step 4 is the honest answer to a budget this module cannot meet. A boundary is
    the only thing that rejoins a key ACROSS messages, so declining to create one
    is fail-closed, and it costs the caller a chunk over its limit rather than
    costing the reader a message stripped of its whitespace and its markup. A key
    the model wrote with a space or emphasis inside it then stays exactly as
    written inside ONE message, which is the reading the whole-text pass already
    accepts. What to do with an oversized chunk is the caller's own decision, and a
    caller that bounds it again has :func:`repaired_for_delivery` to grade what it
    produced.
    """
    safe = redact_for_display(text, redactor)[0]
    chunks = _under_a_safe_budget(cut, safe, budget, redactor, floor)
    if chunks is not None:
        return chunks
    repaired = _redact_only_the_rejoined_span(safe, redactor)
    if repaired is None:
        return [_made_collapse_clean(safe, redactor)]
    chunks = _under_a_safe_budget(cut, repaired, budget, redactor, floor)
    return chunks if chunks is not None else [_made_collapse_clean(repaired, redactor)]


def split_markdown_safe(
    text: str,
    limit: int,
    *,
    reserve: int = 0,
    redactor: Callable[[str], str] | None = None,
    stable: bool = False,
) -> list[str]:
    """Split *text* into chunks of at most ``limit - reserve`` characters.

    ``reserve`` holds back capacity for something the caller appends to every
    chunk (a page counter, a continuation marker). Empty text yields ``[]``;
    text that already fits, a non-positive ``limit``, and a ``reserve`` that
    consumes the whole budget all yield ``[text]`` unchanged.

    Cut preference outside a fence follows Discord's long-standing ladder: a
    paragraph break if one sits at least halfway into the budget, else a line
    break if it sits at least a quarter in, else a hard cut filling the budget.
    The thresholds keep a short leading line from stranding most of the budget.
    Inside a fence only line boundaries are used, and a line is hard-cut only
    when it cannot fit a chunk at all.

    Leading whitespace is never stripped — doing so silently re-indents split
    code. Trailing whitespace is trimmed only when sealing outside a fence,
    where it cannot be content.

    A budget too small to hold a line's own fence scaffolding yields chunks over
    the budget rather than not terminating; callers pass a realistic ``limit``.
    One further chunk may exceed ``limit`` itself, and only by its fence
    scaffolding, when a logical line admits no cut clean on both sides: such a
    line is placed whole whenever the LINE ITSELF fits within ``limit``,
    rather than cut into a fence delimiter its source never contained. Eligibility
    measures the line alone, so the chunk holding it adds the reopener line and
    the synthetic closer on top and may pass ``limit`` by exactly that
    scaffolding; with no scaffolding to carry it stays within ``limit``. Such a
    chunk holds that one line and nothing else. Only a line longer than ``limit``
    is cut without a clean boundary, and there the deferred remainder can still
    read as a delimiter the source line does not. That choice reads the line and
    ``limit`` alone — never the remaining room, the reserved closer, or what the
    chunk already holds — so the cut without a clean boundary is reachable only
    for a line longer than ``limit``.

    ``redactor`` makes the cut itself credential-aware, and a caller that
    delivers each chunk as its own message passes one. The text is redacted
    against the rendered form first, which closes a cut landing mid-line; the
    boundaries are then graded as the reader sees them, and a budget whose
    boundaries are all clean is searched for before anything in the text is given
    up, so ordinary content -- a long wrapped line in a fence, say -- comes back
    exactly as written. The parameter stays optional, because a caller whose
    chunks land inside one message severs nothing a reader can rejoin across
    messages, and the redaction is idempotent, so a caller that already redacted
    its text pays one scan and keeps its bytes.
    """
    if redactor is not None:
        if stable:
            # PREFIX-STABLE: redact the whole text, then cut at the caller's own
            # budget and nowhere else. A streaming caller re-splits its growing
            # body every frame and treats all but the last chunk as delivered, so
            # it needs chunk i to be decided by the text before it and nothing
            # later. Searching for a safer budget reads the WHOLE body, so text
            # arriving later can move a boundary under a message already sent --
            # which a count of delivered chunks cannot detect and no later frame
            # can take back. Such a caller grades its own seam before it treats a
            # chunk as final, and holds one it cannot yet vouch for.
            return split_markdown_safe(
                redact_for_display(text, redactor)[0], limit, reserve=reserve
            )
        # The recursive cut passes no redactor, so this runs one level deep.
        # ``reserve`` travels with it, and is the floor of the budget search: a
        # budget it consumes whole would return the text unsplit.
        return _cut_where_no_key_rejoins(
            lambda body, room: split_markdown_safe(body, room, reserve=reserve),
            text,
            limit,
            redactor,
            reserve,
        )
    chunks, _ = split_markdown_safe_with_tier(text, limit, reserve=reserve)
    return chunks


def split_markdown_safe_with_tier(
    text: str, limit: int, *, reserve: int = 0
) -> tuple[list[str], bool]:
    """Split like :func:`split_markdown_safe` but declare the tier.

    Returns ``(chunks, degraded)`` where ``degraded`` is True iff the split
    entered the context-degrading tier — a logical line longer than ``limit``
    was cut without a clean boundary on both sides, so the deferred remainder
    can read as a delimiter the source line never contained. Discord's
    ``_rotate_on_length`` consumes this instead of probing with a synthetic
    ``![x](/tmp/x.png)`` reference.

    The plain :func:`split_markdown_safe` keeps its ``list[str]`` signature so
    every other channel stays unchanged. The redactor/stable credential-aware
    paths belong to :func:`split_markdown_safe` and never reach the tier form.
    """
    if not text:
        return [], False
    cap = limit - reserve
    if limit <= 0 or cap <= 0 or len(text) <= cap:
        return [text], False

    out: list[str] = []
    degraded = False
    work: list[_Frag] = _lines(text)
    pos = 0  # index of the next fragment to place
    buf: list[_Frag] = []  # fragments accumulated for the current chunk
    states: list[_Fence | None] = []  # fence state AFTER each buffered fragment
    fence: _Fence | None = None  # fence open at the current source position
    reopen = ""  # synthetic opener line starting the current chunk
    used = 0  # characters already committed to the current chunk

    while pos < len(work):
        frag, line, is_tail = work[pos]
        # A last line with no newline yet is UNCLASSIFIED, not classified-so-far.
        # One more character can invert it — "```x" opens a block and "```x`"
        # does not, and inside a ````block a "```" run closes nothing until a
        # fourth backtick arrives — so a seal taken from that state would be
        # rewritten by the rest of the line.
        settled = is_tail and line.endswith("\n")
        after = _advance(fence, line) if settled else fence
        # Such a line also reserves NOTHING, not even the current fence's closer:
        # the chunk holding it is the live tail, which is never sealed, and any
        # reservation would shrink once its newline arrived — loosening the fit
        # and merging back a chunk already sealed before it. Reserving nothing
        # can only tighten as the line grows, which merely seals sooner.
        hold = _seal_cost(after) if settled else 0
        if used + len(frag) + hold <= cap:
            buf.append(work[pos])
            states.append(after)
            used += len(frag)
            fence = after
            pos += 1
            continue

        # How much of this fragment the chunk can still take. At least one
        # character even where the scaffolding already spent the whole budget:
        # forward progress outranks the budget in that regime, which is the one
        # the module documents as over-budget rather than non-terminating.
        take = max(1, cap - used - _seal_cost(fence))
        fits = len(frag) <= take
        # The widest cut at or below ``take``, and whether it is clean on BOTH
        # sides (``clean`` is 0 when no width is). Consulted for EVERY fragment
        # that does not fit, whatever the arithmetic above worked out to: an
        # arithmetic branch that skips this bypasses the ladder below at budgets
        # a fence's scaffolding consumes whole. Both read
        # only ``frag[: take + 1]``, which is already complete whenever a cut is
        # on the table, so neither answer moves as a still-arriving line grows.
        width = 0 if fits else _safe_cut(fence, frag, take)
        if width and not _OPENER_LEAD.match(line):
            # A cut inside a link moves back to its ``[``.
            width = _before_an_open_link(fence, frag, width, max(1, cap // 4 - used))
        clean = width if width and frag[width] not in _DELIM_LEAD else 0
        if buf and (fence is not None or used >= cap // 4 or fits or not clean):
            # Seal at a boundary. This empties the buffer, so the next iteration
            # must consume or hard-cut — two seals can never run back to back,
            # which is what makes the loop terminate.
            #
            # ``not clean`` seals for a fragment no cut fits cleanly, handing it
            # the whole budget of a fresh chunk before any dirty cut is
            # considered. That trigger reads cut cleanliness alone, never how
            # long the line turns out to be: a seal keyed on the length of a line
            # still arriving would land elsewhere once the rest of it did,
            # rewriting a chunk already sent.
            keep = len(buf) if fence is not None else _boundary(buf, states, cap, len(reopen))
            chunk = _seal(reopen, buf[:keep], states[keep - 1])
            if chunk:
                out.append(chunk)
            work[pos:pos] = buf[keep:]  # defer what this chunk did not take
            fence = states[keep - 1]
            reopen = f"{fence.opener}\n" if fence else ""
            used = len(reopen)
            buf, states = [], []
            continue

        # THE ELIGIBILITY LADDER. Which of the three placements this fragment
        # takes is decided here, from the LINE and the caller's ``limit`` alone,
        # so none of the arithmetic above can route around it. Every earlier
        # defect in this cluster was exactly that: eligibility wired as a guard
        # along one arithmetic path, and another path reaching a dirty cut
        # without passing it.
        if len(line) <= limit:
            # The line is deliverable in ONE chunk, so it is cut only where a cut
            # is clean on both sides and placed WHOLE (``cut`` 0) where none is.
            # No dirty cut is reachable from this branch, at any ``take``.
            cut = clean
        else:
            # A line longer than the caller's full ``limit`` fits no chunk whole,
            # so it must be cut: cleanly where a clean width exists, else at the
            # widest prefix-clean width — the documented residue, where the
            # deferred remainder can still read as a delimiter the source line
            # never contained. This is the ONLY dirty cut in the function.
            if not clean:
                degraded = True
            cut = width

        if not cut:
            # Take the fragment whole: either it fits, or no cut is clean on both
            # sides and the line it came from fits within the caller's full
            # ``limit``. That second test measures the LINE alone — not the fence
            # scaffolding it needs, and not what the chunk already holds, which
            # the seal above reduced to the reopen line. So the chunk becomes
            # reopen + line + closer and may pass ``limit`` by exactly that
            # scaffolding, which is the cheaper of the two costs: measuring the
            # scaffolding in would refuse a line that fits ``limit`` on its own
            # and cut it into a fence delimiter the source never contained.
            # Either way the fragment's fence transition travels with it —
            # splitting an opener line from the state it opens would strand the
            # reopen and unbalance every later chunk.
            buf.append(work[pos])
            states.append(after)
            used += len(frag)
            fence = after
            pos += 1
            continue

        # Cut the line mid-way, at the width the ladder chose.
        buf.append((frag[:cut], line, False))
        states.append(fence)
        used += cut
        work[pos] = (frag[cut:], line, is_tail)

    tail = reopen + "".join(f for f, _, _ in buf)
    if tail:
        # No synthetic closer: the final chunk keeps an unclosed fence open so a
        # streaming caller can keep appending to it.
        out.append(tail)
    return out, degraded


def chunk_utf8_bytes(
    text: str, max_bytes: int, *, redactor: Callable[[str], str] | None = None
) -> list[str]:
    """Split *text* into chunks of at most *max_bytes* UTF-8 bytes.

    Lossless and code-point-safe: the concatenation of the result always equals
    the input, and no chunk ends mid-sequence. Slicing the ENCODED bytes and
    re-decoding with ``errors="ignore"`` finds the largest whole-code-point
    prefix; the loop then resumes from exactly the characters consumed.

    This is the byte-limit primitive, with no markdown awareness at all — it
    will happily cut through a fence. Callers wanting fence-safe chunks under a
    byte cap use :func:`split_markdown_bytes`, which only falls back here for a
    fragment that admits no clean cut. A non-positive *max_bytes* disables
    chunking, matching ``chunk_text``.

    ``redactor`` carries the same meaning as in :func:`split_markdown_safe`, for
    the same reason: a byte budget knows nothing about credentials either, so a
    caller delivering each chunk as its own message passes one. This splitter
    keeps the whitespace a cut lands on rather than trimming it, but the client
    drops it when it renders the message, which is why the boundary grade reads
    the stripped pair. Losslessness then holds whenever a budget cuts safely,
    which is what the search tries before anything in the text is given up.
    """
    if redactor is not None:
        return _cut_where_no_key_rejoins(chunk_utf8_bytes, text, max_bytes, redactor)
    if not text:
        return []
    if max_bytes <= 0:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        encoded = remaining.encode("utf-8")
        if len(encoded) <= max_bytes:
            chunks.append(remaining)
            break
        piece = encoded[:max_bytes].decode("utf-8", errors="ignore")
        if not piece:
            # max_bytes is smaller than this single code point. Emitting it
            # whole overshoots the budget by a couple of bytes; dropping it
            # would lose content and looping would never terminate.
            piece = remaining[0]
        else:
            # Back off to a grapheme boundary so a mark, flag half or ZWJ tail does
            # not open the next chunk; a cluster wider than the budget keeps the cut.
            back = len(piece)
            while back > 0 and joins_previous(remaining, back):
                back -= 1
            if back > 0:
                piece = piece[:back]
        chunks.append(piece)
        remaining = remaining[len(piece) :]
    return chunks


def split_markdown_bytes(text: str, max_bytes: int, *, reserve: int = 0) -> list[str]:
    """Fence-safe split under a UTF-8 BYTE budget rather than a character one.

    :func:`split_markdown_safe` counts characters, which is the right measure
    for most platforms and the wrong one for a platform whose limit is bytes
    (Webex caps a message at 7439 bytes): a chunk of CJK text can sit well under
    a character budget and still be rejected, and a send path that truncates the
    overflow loses the tail silently.

    Measure, don't predict. A budget of ``max_bytes`` characters cannot overflow
    for ASCII, so the first attempt is the common case and costs one pass. When
    a chunk does measure over, the character budget is shrunk by the observed
    overflow ratio and the split is retried — reading the real encoded length
    beats reasoning about worst-case bytes per character, which would divide the
    budget by four and fragment every ASCII answer into quarters.

    A chunk that still does not fit after the ladder goes through it again on
    its own, from one character under its length (never under the ladder's
    16-character floor), and the chunks that fit are kept as they are. A chunk
    this second pass leaves over is byte-sliced through
    :func:`chunk_utf8_bytes`, and only that chunk: a fence spanning a cut is a
    rendering defect, but a lost tail is data loss, so the byte cap wins when
    the two conflict. This is reachable for input the character splitter itself
    documents as over-budget — a single line longer than the whole budget, or a
    budget too small to hold a line's fence scaffolding.

    ``reserve`` holds back bytes for something the caller appends to every
    chunk, matching :func:`split_markdown_safe`. Empty text yields ``[]``; text
    that already fits, a non-positive *max_bytes*, and a *reserve* consuming the
    whole budget all yield ``[text]`` unchanged.
    """
    if not text:
        return []
    budget = max_bytes - reserve
    if max_bytes <= 0 or budget <= 0:
        return [text]
    if len(text.encode("utf-8")) <= budget:
        return [text]

    out: list[str] = []
    for chunk in _shrink_to_bytes(text, budget, budget):
        if len(chunk.encode("utf-8")) <= budget:
            out.append(chunk)
            continue
        # The ladder hands back whole a chunk with no more characters than the
        # limit. Cut one still over on its own, from the larger of one character
        # under its length and the floor, so the splitter cuts it by its own
        # rules and seals a fence it cuts; a smaller limit for the whole text
        # could cut lines in the chunks that fit.
        start = max(_MIN_BYTE_SHRINK_LIMIT, len(chunk) - 1)
        for piece in _shrink_to_bytes(chunk, budget, start, cut_worst=True):
            if len(piece.encode("utf-8")) <= budget:
                out.append(piece)
            else:
                out.extend(chunk_utf8_bytes(piece, budget))
    return out


def _shrink_to_bytes(text: str, budget: int, limit: int, *, cut_worst: bool = False) -> list[str]:
    """Split *text* at a character *limit* shrunk until every chunk fits *budget* bytes.

    It stops after ``_BYTE_SHRINK_ROUNDS`` re-splits, so a chunk can still measure
    over. With *cut_worst* every new limit above the floor is also under the
    worst chunk's own length, so that chunk is cut rather than handed back whole.
    """
    chunks = split_markdown_safe(text, limit)
    for _ in range(_BYTE_SHRINK_ROUNDS):
        worst = max(chunks, key=lambda c: len(c.encode("utf-8")))
        widest = len(worst.encode("utf-8"))
        if widest <= budget or limit <= _MIN_BYTE_SHRINK_LIMIT:
            break
        # Scale the character budget by how far the worst chunk overshot, and
        # always make progress: integer rounding on a near-miss could otherwise
        # reproduce the same limit and spin out the rounds for nothing.
        scaled = limit * budget // widest
        if cut_worst:
            scaled = min(scaled, len(worst) - 1)
        limit = max(_MIN_BYTE_SHRINK_LIMIT, min(scaled, limit - 1))
        chunks = split_markdown_safe(text, limit)
    return chunks


def _lines(text: str) -> list[_Frag]:
    """Split *text* on ``\\n`` into fragments that rejoin to it exactly.

    Only ``\\n`` is a boundary. ``str.splitlines`` would also break on ``\\v``,
    ``\\f`` and ``\\u2028``, offering cut points no chat platform renders as a
    line break. A ``\\r\\n`` line keeps its ``\\r``; fence matching strips it.
    """
    frags: list[_Frag] = []
    start = 0
    while start < len(text):
        end = text.find("\n", start)
        line = text[start:] if end < 0 else text[start : end + 1]
        frags.append((line, line, True))
        start += len(line)
    return frags


def _advance(fence: _Fence | None, line: str) -> _Fence | None:
    """The fence state after *line*, given *fence* was open before it."""
    body = line[:-1] if line.endswith("\n") else line
    if body.endswith("\r"):
        body = body[:-1]
    if fence is not None:
        # Fence content is opaque: only a long-enough run of the SAME character
        # closes the block, so a ``` line inside a ````diff block stays content.
        m = _CLOSE_RE.match(body)
        if m and m.group(1)[0] == fence.char and len(m.group(1)) >= fence.length:
            return None
        return fence
    m = _BACKTICK_OPEN_RE.match(body) or _TILDE_OPEN_RE.match(body)
    if m:
        return _Fence(char=m.group(1)[0], length=len(m.group(1)), opener=body)
    return None


def iter_fence_spans(text: str) -> Iterator[tuple[int, int]]:
    """Yield ``(start, end)`` character spans of *text* inside a fenced code block.

    Each span covers the opener line through the end of the closer line, so
    everything a fence encloses -- and the delimiter lines themselves -- falls
    inside one. A fence left open runs to the end of *text*: content after a
    dangling opener renders as code. Spans are yielded in order and never overlap.

    This is the whole-text view of the same machine :func:`split_markdown_safe`
    runs on: both drive :func:`_advance`, so the open/close rule -- which run
    length closes which fence character -- exists once. A consumer that needs to
    know "is this offset inside code?" uses this instead of re-deriving the rule,
    because a second spelling of it diverges on the next CommonMark fix. Line
    boundaries come from :func:`_lines` for the same reason.
    """
    fence: _Fence | None = None
    open_at = 0
    pos = 0
    # _lines rejoins to `text` exactly, so `pos` tracks true character offsets
    # and reaches len(text) on the final line -- no clamping needed.
    for line, _full, _terminated in _lines(text):
        line_start = pos
        pos += len(line)
        after = _advance(fence, line)
        if fence is None and after is not None:
            open_at = line_start
        elif fence is not None and after is None:
            yield open_at, pos
        fence = after
    if fence is not None:
        yield open_at, len(text)


def rewrite_outside_fences(text: str, rewrite: Callable[[str], str]) -> str:
    """*text* with *rewrite* applied to each stretch that lies outside a fenced block.

    A fence's content is returned byte for byte, delimiter lines included, so a
    whitespace rewrite (a cap on blank lines, say) never reaches code, where a
    blank line separates two functions. The stretches are cut where
    :func:`iter_fence_spans` puts the fences.

    A fence's span ends after its closer's own line terminator, but that
    terminator also begins whatever blank run follows the block. The span is
    therefore shortened by that one newline, so *rewrite* reads the run as one
    piece, the way it reads a run anywhere else in the text. A run that touches a
    fence from outside is rewritten exactly as it is in text with no fence.
    """
    parts: list[str] = []
    pos = 0
    for start, end in iter_fence_spans(text):
        if text.endswith("\n", start, end):
            end -= 1
        parts.append(rewrite(text[pos:start]))
        parts.append(text[start:end])
        pos = end
    parts.append(rewrite(text[pos:]))
    return "".join(parts)


def close_open_fence(text: str) -> str:
    """*text*, with a closer line appended when it ends inside a fenced block.

    A caller that appends lines of its own after a user's text (a channel's
    attachment paths) uses this so a fence the user left open ends before
    them: otherwise a later delimiter line -- inside an attached file's body,
    say -- closes that fence after the appended lines and turns them into code.
    *text* that ends outside every fence is returned unchanged.
    """
    fence: _Fence | None = None
    for line, _full, _terminated in _lines(text):
        fence = _advance(fence, line)
    if fence is None:
        return text
    separator = "" if text.endswith("\n") else "\n"
    return f"{text}{separator}{fence.closer}"


#: The start of a line that is, or could become, a fence delimiter: up to three
#: spaces, then a backtick or tilde. A cut after this prefix splits a delimiter.
_DELIMITER_PREFIX_RE = re.compile(r" {0,3}[`~]")


def fence_line_safe_offset(text: str, offset: int) -> int:
    """*offset*, moved back to its line's start when the cut would split a delimiter.

    :func:`rebalance_fenced_cuts` reads fence state only from finished lines, so a
    cut that lands inside a delimiter line breaks the fence it repairs: half a
    closer leaves the reopened block unclosed, and half of a nested ```` ```lang ````
    line reads as a closer on one side and loses its backticks on the other. The
    cut moves to the start of its line when the part before the cut starts like a
    delimiter, or when a mid-line cut leaves the part after it starting like one
    (that part opens the next piece's first line). The answer can be ``0``, which callers
    already read as "no cut". A moved cut is a NEW boundary: the caller grades
    what it sends again, as it does for every repaired pair.
    """
    if offset <= 0 or offset >= len(text):
        return offset
    line_start = text.rfind("\n", 0, offset) + 1
    partial = text[line_start:offset]
    if _DELIMITER_PREFIX_RE.match(partial):
        return line_start
    # The rest of a cut line starts the next piece's first line, after the reopener,
    # so a mid-line cut right before a backtick or tilde run turns body text into a
    # delimiter there.
    if partial and _DELIMITER_PREFIX_RE.match(text, offset):
        return line_start
    return offset


def cut_head_fence_safe(text: str, limit: int) -> tuple[str, int]:
    """The head of *text* in at most *limit* chars, with a fence the cut left open closed.

    Returns ``(kept, carried)``: *kept* is the text to show and *carried* how many
    characters of *text* it holds, so a caller's omission count stays exact. A cut
    inside a fenced block ends with that block's closer on its own line, so the notice
    a caller appends after it is not read as code. The closer is charged to *limit*:
    *kept* is never longer than a bare ``text[:limit]``. A cut whose last line part
    would open or close a block, as the fence reader reads it, moves to that line's
    start; any other cut stays put.
    """
    if len(text) <= limit:
        return text, len(text)
    cut = max(0, limit)
    while True:
        line_start = text.rfind("\n", 0, cut) + 1
        if line_start < cut:
            fence: _Fence | None = None
            for line, _full, _terminated in _lines(text[:line_start]):
                fence = _advance(fence, line)
            if (_advance(fence, text[line_start:cut]) is None) != (fence is None):
                cut = line_start
        kept = close_open_fence(text[:cut])
        over = len(kept) - limit
        if over <= 0:
            return kept, cut
        cut = max(0, cut - over)


def cut_tail_fence_safe(text: str, limit: int) -> str:
    """The tail of *text* in at most *limit* chars, reopening a fence the cut starts inside.

    When the cut lands inside a fenced block that closes later in *text*, the block's
    own opener line is put back in front of the tail, so the kept text never starts
    with a closer that has no opener (which would turn everything after it into code).
    A block that never closes is not reopened: its closer is not in the tail either.
    The opener is charged to *limit*: the result is never longer than a bare
    ``text[-limit:]``, and paying for it never moves the cut past the end of a line. A
    cut that would split a delimiter line, or leave a line part that reads as one,
    starts at the next line instead. Any other cut stays where ``text[-limit:]`` puts
    it, so a long line keeps its tail. ``""`` when nothing fits.
    """
    if len(text) <= limit:
        return text
    # (line start, line end, role, index of the fence open before the line). Only
    # "\n" ends a line, as in the fence reader, so the offsets line up with it.
    lines: list[tuple[int, int, str, int | None]] = []
    openers: list[str] = []
    closed: set[int] = set()
    pos = 0
    fence: int | None = None
    for segment, (line, role) in zip(text.split("\n"), iter_fence_lines(text)):
        end = min(len(text), pos + len(segment) + 1)
        lines.append((pos, end, role, fence))
        if role == FENCE_OPEN:
            openers.append(line)
            fence = len(openers) - 1
        elif role == FENCE_CLOSE and fence is not None:
            closed.add(fence)
            fence = None
        pos = end
    start = len(text) - max(0, limit)
    index = 0
    while start < len(text):
        while lines[index][1] <= start:
            index += 1
        line_start, line_end, role, before = lines[index]
        mid_line = start > line_start
        if mid_line and (role in (FENCE_OPEN, FENCE_CLOSE) or _OPENER_LEAD.match(text, start)):
            start = line_end
            continue
        prefix = openers[before] + "\n" if before in closed else ""
        over = len(prefix) + len(text) - start - limit
        if over <= 0:
            return prefix + text[start:]
        start = min(start + over, line_end)
    return ""


def rebalance_fenced_cuts(pieces: Sequence[str]) -> list[str]:
    """*pieces* (consecutive SOURCE slices) with every cut through a fence sealed.

    A caller that cuts raw source at an offset of its own choosing -- a
    credential-graded boundary rather than one :func:`split_markdown_safe` chose --
    can land inside an open fence. Sent as is, the head carries an opener with no
    closer and the next piece starts mid-block, so the code shows as prose and the
    next piece's real closer opens a block that never ends. Each piece that ends
    inside a fence gets the fence's own closer on a new line, and the piece after
    it is reopened with the original opener line, the same repair the splitter
    makes at its own cuts. The last piece is never closed: it may still be
    streaming toward its real closer.

    The fence state at a cut is read from the whole source up to it, through
    :func:`_advance`, and only from lines that end before the cut: a line split
    by the cut has not finished, so it has not opened or closed anything yet.
    """
    out: list[str] = []
    fence: _Fence | None = None
    carry = ""
    reopen = ""
    last = len(pieces) - 1
    for i, piece in enumerate(pieces):
        body = reopen + piece
        carry += piece
        *done, carry = carry.split("\n")
        for line in done:
            fence = _advance(fence, line + "\n")
        if i == last or fence is None:
            out.append(body)
            reopen = ""
            continue
        if not body.endswith("\n"):
            body += "\n"
        out.append(body + fence.closer)
        reopen = fence.opener + "\n"
    return out


def iter_fence_lines(text: str) -> Iterator[tuple[str, str]]:
    """Yield ``(line, role)`` for every logical line of *text*.

    ``line`` is the line without its terminator (``\\n``, and a ``\\r`` before
    it). ``role`` is one of :data:`FENCE_OUTSIDE`, :data:`FENCE_OPEN`,
    :data:`FENCE_BODY`, :data:`FENCE_CLOSE`.

    This is the per-LINE view of the machine :func:`iter_fence_spans` views as
    character spans, and it exists for the one thing spans cannot answer: which
    lines are the delimiters. A channel whose own markup has a single code
    marker and no info string (WhatsApp: always ```````, never
    `````python``) has to REWRITE the delimiter lines while
    leaving the content between them byte-exact, and telling those apart from a
    span plus offsets is ambiguous for a fence left open -- its last line is
    content, but it sits where a closer would. Deriving it from a second fence
    regex is what this module exists to prevent.

    A fence left open yields no :data:`FENCE_CLOSE`, which is how a caller
    detects it: the block is unterminated and the caller owns what to append.
    """
    fence: _Fence | None = None
    for line, _full, _terminated in _lines(text):
        body = line[:-1] if line.endswith("\n") else line
        if body.endswith("\r"):
            body = body[:-1]
        before = fence
        fence = _advance(fence, line)
        if before is None and fence is not None:
            role = FENCE_OPEN
        elif before is not None and fence is None:
            role = FENCE_CLOSE
        elif fence is not None:
            role = FENCE_BODY
        else:
            role = FENCE_OUTSIDE
        yield body, role


def _safe_cut(fence: _Fence | None, frag: str, room: int) -> int:
    """The widest cut at or below *room* that invents no fence line on EITHER side.

    A hard cut splits one logical line across a chunk boundary, and BOTH halves
    then start a rendered line the receiver applies the fence grammar to:

    * the prefix ends its own chunk — ``"```abc"`` cut out of ``"```abc`rest"``
      is a valid opener while the whole line is not, and a ``"```"`` cut out of
      longer content closes an open block early, leaving the chunk's own
      synthetic closer to read as a fresh opener;
    * the remainder opens the NEXT chunk — ``"aaaaa```x"`` cut at five emits a
      remainder ``"```x"`` that opens a block the source line never contained
      (its run is mid-line prose), and inside a fence a remainder that is
      nothing but a long enough run closes a block its own line does not.

    So a candidate is accepted only when neither half moves the fence state, and
    the widest such candidate wins. It must also keep every visible character
    whole (`messaging.graphemes.joins_previous`, the grapheme rule the
    other cutters share): a flag, a ZWJ emoji or an accented letter
    cut in two shows as broken glyphs on both sides. The reference is the state BEFORE the line,
    never the line's own transition: for a line still arriving that transition is
    revocable, so keying the cut on it would move an already-sealed boundary once
    the rest of the line landed.

    The remainder is judged by its FIRST character rather than parsed, and that
    is what keeps prefix stability. A delimiter line must begin with indent or
    the run itself, so any other character rules the remainder out for good,
    whatever arrives after it. Parsing it would instead read text that is still
    growing, where the verdict flips as it grows — ``"```x"`` is an opener until
    a fourth backtick disqualifies it, and ``"``"`` is inert until a third
    backtick completes a run — which would move a cut already sealed one
    character earlier.

    A run of fewer than three backticks or tildes can never be a delimiter, so
    widths 1 and 2 always clear the prefix test, and the fallback therefore lands
    at one or more characters: the caller's forward-progress guarantee survives.
    The caller tells the two answers apart by re-testing the returned width's
    remainder, and reaches for the fallback only for a line too long to place
    whole. *room* is below ``len(frag)``, so the remainder always has a first
    character to test.
    """
    widest = 0
    for width in range(room, 0, -1):
        if _advance(fence, frag[:width]) is not fence:
            continue
        widest = widest or width
        if frag[width] not in _DELIM_LEAD and not joins_previous(frag, width):
            return width
    return widest


def _before_an_open_link(fence: _Fence | None, frag: str, width: int, floor: int) -> int:
    """*width*, or the ``[`` of the link a cut there would tear, when moving back is clean.

    Each chunk is posted on its own, so a cut inside ``[label](url)`` ends one post with a
    dead ``[label](https://exa`` and opens the next with the url's tail. The cut stays at
    *width* inside a fence, after a backslash or ``!``, inside a code span, when fewer than
    *floor* characters would remain, and where :func:`_safe_cut` calls a cut unclean, so a
    link near the start of a chunk, or longer than one, is still cut at the budget. Only
    ``frag[:width + 1]`` is read: no look-ahead, so the cut stays prefix-stable.
    """
    start = frag.rfind("[", 0, width)
    if fence is not None or start < floor or frag[start - 1] in "\\!":
        return _before_a_bare_url(fence, frag, width, floor)
    end = width + 1 if frag[width] == "(" else width
    if (
        frag.count("`", 0, start) % 2
        or not _OPEN_LINK.match(frag, start, end)
        or _advance(fence, frag[:start]) is not fence
        or joins_previous(frag, start)
    ):
        return _before_a_bare_url(fence, frag, width, floor)
    return start


def _before_a_bare_url(fence: _Fence | None, frag: str, width: int, floor: int) -> int:
    """*width*, or the start of the bare url a cut there would tear, when moving back is clean.

    A platform links a bare ``https://...`` by itself, so a cut inside one ends the post with a
    WORKING link to the wrong page -- the url's head -- and opens the next post with its tail
    as text. A cut inside the scheme itself (``htt|ps://``) moves back too, judged by the
    character after the cut, and an angle autolink keeps its ``<``. The guards are the
    Markdown link's: no move inside a fence, inside a code span, for the url of a Markdown
    link (``](`` before it, which that rule owns), when fewer than *floor* characters would
    remain, or where the cut there is not clean. Only ``frag[:width + 1]`` is read, so the
    cut stays prefix-stable.
    """
    if fence is not None or frag[width].isspace():
        return width
    lo = width
    while lo > 0 and not frag[lo - 1].isspace():
        lo -= 1
    # The LAST url start before the cut is the one the cut is inside: a whole scheme
    # before the cut, or one the cut splits, read up to the character after the cut.
    start = -1
    for m in _BARE_URL_START.finditer(frag, lo, width):
        if _opens_a_url(frag, m.start(), lo, start >= 0):
            start = m.start()
    for p in range(max(lo, width - _BARE_URL_SCHEME_MAX + 1), width):
        head = frag[p : width + 1].lower()
        if _opens_a_url(frag, p, lo, 0 <= start < p) and any(
            s.startswith(head) for s in _BARE_URL_SCHEMES
        ):
            start = max(start, p)
            break
    # A url ends at whitespace or at a character no url carries unescaped (CJK prose,
    # fullwidth punctuation), so a cut past that point is not inside it.
    # shortcut: a url with a raw non-ASCII path (``/wiki/中文``) is still cut at the
    # budget there; read a url's extent by the platform's own autolink rule if one is
    # ever needed.
    if start < 0 or not frag[start:width].isascii():
        return width
    if start > lo and frag[start - 1] == "<":
        start -= 1
    if (
        start < floor
        or frag.endswith("](", 0, start)
        or frag.count("`", 0, start) % 2
        or _advance(fence, frag[:start]) is not fence
        or joins_previous(frag, start)
    ):
        return width
    return start


def _opens_a_url(frag: str, at: int, lo: int, inside: bool) -> bool:
    """Whether a scheme at *at* starts a url: at the word's start or after a character
    that is not an ASCII letter or digit (``**https://``, ``Log:https://``). *inside*
    says a url already started earlier in the word; a scheme then starts a new one only
    after a character that url would not carry (``(``, ``,``), never after ``/`` or ``=``."""
    if at == lo:
        return True
    before = frag[at - 1]
    if before.isascii() and before.isalnum():
        return False
    return not (inside and before in _URL_INNER_CHARS)


def _seal_cost(fence: _Fence | None) -> int:
    return fence.seal_cost if fence else 0


def _seal(reopen: str, buf: list[_Frag], fence: _Fence | None) -> str:
    """Render the buffered fragments as one finished chunk."""
    body = reopen + "".join(f for f, _, _ in buf)
    if fence is None:
        return body.rstrip()
    # Inside a fence trailing whitespace is content, so it survives; only the
    # closer is added, on its own line.
    if not body.endswith("\n"):
        body += "\n"
    return body + fence.closer


def _boundary(buf: list[_Frag], states: list[_Fence | None], cap: int, base: int) -> int:
    """How many buffered fragments to seal when cutting outside a fence.

    Returns at least 1. Prefers the last paragraph break sitting at least
    halfway into the budget; otherwise seals everything buffered, minus a
    trailing pipe-bearing line when an earlier cut is nearby.

    That last rule reads only buffered text on purpose. Checking whether the
    NEXT line is a separator row would identify table headers exactly, but it
    would make this cut depend on text after it — and a prefix arriving
    mid-line would then produce a different chunk, breaking the streaming
    contract that outranks table cosmetics. Pulling back any table-ish trailing
    line keeps a header with its separator, at the price of an occasionally
    early cut on prose that merely contains a pipe.
    """
    chars = base
    para = 0
    for i in range(len(buf) - 1):
        chars += len(buf[i][0])
        # A blank line inside a fence is code, not a paragraph break.
        if not buf[i][0].strip() and states[i] is None and chars >= cap // 2:
            para = i + 1
    if para:
        return para
    last = buf[-1][0]
    if len(buf) > 1 and "|" in last and not _is_table_separator(last):
        head = base + sum(len(f) for f, _, _ in buf[:-1])
        if head >= cap // 4:
            return len(buf) - 1
    return len(buf)


def _is_table_separator(line: str) -> bool:
    """True if *line* is a GFM table separator row (``| --- |``, ``---|---``).

    Deliberately loose: this only nudges a cut point, so over-matching costs a
    slightly earlier cut and never corrupts output.
    """
    s = line.strip()
    return bool(s) and set(s) <= _TABLE_SEP_CHARS and "-" in s and "|" in s
