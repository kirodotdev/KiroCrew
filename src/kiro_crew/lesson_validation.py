"""Shared validation for durable lesson text."""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Callable, Sequence

from kiro_crew import context_omissions, injection_receipts
from kiro_crew.cjk_script import is_cjk_char, script_runs
from kiro_crew.lesson_tiers import (  # noqa: F401 - re-exported for existing importers
    LESSON_APPLIES_ALWAYS,
    LESSON_APPLIES_ON_TOPIC,
    LESSON_APPLIES_UNSTATED,
    LESSON_APPLIES_VALUES,
)
from kiro_crew.model_registry import MODEL_ID_LITERAL_PATTERN
from kiro_crew.sentence_marks import SPACED_SENTENCE_ENDS, SPACELESS_SENTENCE_ENDS


def utf8_encodable(value: str) -> bool:
    """False for a string holding a lone surrogate (JSON-legal, UTF-8-illegal).

    ``json.loads`` accepts a ``\\udXXX`` escape as a lone surrogate, but
    ``str.encode()`` refuses it, so such a value crashes any path that hashes or
    stores it as bytes. Callers screen it out before that point.
    """
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


_MODEL_ID_TOKEN_RE = rf"{MODEL_ID_LITERAL_PATTERN}" r"(?:\w|[.-](?=\w))*" r"(?!\w|[.-](?=\w))"
_MODEL_CLAUSE_END_RE = (
    rf"(?=$|\n|[.,;:!?){SPACED_SENTENCE_ENDS}{SPACELESS_SENTENCE_ENDS}\]]|\s+(?:"
    r"for|when|whenever|if|unless|in|on|at|to|over|instead|rather|and|or|but|as|"
    r"with|without|because|since|by|until|while|so|only|from|during|before|after|"
    r"except|via|per|not"
    r")\b)"
)
_RUNNING_AS_MODEL_IDENTITY_RE = (
    r"(?:(?:the\s+)?(?:current|active|selected)\s+model\b"
    r"|(?:the\s+)?(?:current|active|selected)\s+backend\s+model\b"
    rf"|(?:the\s+)?(?:current|active|selected)\s+backend\b{_MODEL_CLAUSE_END_RE}"
    r"|(?:the\s+)?(?:model\s+backend|backend\s+model)\b"
    r"|(?:the\s+)?model\b"
    rf"|(?:(?:the\s+)?(?:model|backend)\s+)?{_MODEL_ID_TOKEN_RE})"
)
_VOLATILE_MODEL_FACT_RE = re.compile(
    r"\b(?:current|active)\s+model(?:\s+identity)?\s*"
    r"(?:is\b|was\b|changes?\b|shown\b|[:=])"
    rf"|\b(?:selected|session)\s+model(?:\s+identity)?\s*"
    rf"(?:is\b|was\b|[:=])\s*{MODEL_ID_LITERAL_PATTERN}"
    r"|\b(?:selected|session)\s+model\s+identity\s*(?:changes?\b|shown\b)"
    rf"|\brunning\s+as\s+{_RUNNING_AS_MODEL_IDENTITY_RE}",
    re.IGNORECASE,
)
_MODEL_SELECTION_VERB_RE = (
    r"(?:(?:use|choose|select|prefer)\b(?!\s+of\b)" r"|switch\s+to\b|stick\s+with\b)"
)
_MODEL_OBJECT_RE = (
    r"(?:(?:the|a|an|this|that|our|your)\s+)?"
    r"(?:(?:default|primary|fallback|cheaper|newer|latest|same)\s+)?"
    r"(?:(?:model|backend|provider)\s+)?"
    rf"{_MODEL_ID_TOKEN_RE}"
    r"(?:\s+(?:model|backend|provider)\b)?"
    rf"{_MODEL_CLAUSE_END_RE}"
)
_BEHAVIORAL_MODEL_PIN_RE = re.compile(
    rf"(?:\b(?:always|never|should|must)\s+{_MODEL_SELECTION_VERB_RE}"
    rf"|(?:^|[.!?{SPACED_SENTENCE_ENDS}]\s+|[{SPACELESS_SENTENCE_ENDS}]\s*|\n\s*)"
    rf"\s*(?:(?:for|when)\b[^,\n]{{0,120}},\s*)?"
    rf"(?:(?:please|kindly)\s+)?(?:do\s+)?"
    rf"{_MODEL_SELECTION_VERB_RE})"
    rf"\s+{_MODEL_OBJECT_RE}",
    re.IGNORECASE,
)


def contains_volatile_lesson_fact(
    rule: object,
    negative: object = None,
) -> bool:
    """Whether either persisted field records runtime identity or a model pin.

    Runtime model-identity assertions and recognized imperatives whose selected
    concrete model-ID object ends its clause are volatile in every category. A
    version literal or an ID that qualifies a following tooling noun is durable,
    including in a NOT-clause.
    """
    rule_text = rule if isinstance(rule, str) else ""
    negative_text = negative if isinstance(negative, str) else ""
    return any(
        _VOLATILE_MODEL_FACT_RE.search(text) or _BEHAVIORAL_MODEL_PIN_RE.search(text)
        for text in (rule_text, negative_text)
        if text
    )


def oversized_lesson_reason(rule: object, negative: object = None) -> str | None:
    """``rule_too_long`` or ``negative_too_long`` for a field over a new lesson's cap.

    ``LEARN_ADD_SCHEMA`` caps both fields at ``MAX_SHORT_STRING`` characters for
    ``learn_add``, ``POST /api/lessons`` and ``kirocrew learn add``; every other
    writer of a NEW lesson asks this, so the cap holds whoever writes. A stored
    lesson that is already longer is not judged here: re-tier, delete, edit and
    the legacy import reach it without this check, and the onboarding import
    keeps its own paragraph limit instead. The length is the value's
    as given: each writer passes the form it stores (stripped where it strips,
    raw where it keeps the raw text), so padding can neither slip a long value
    past the cap nor push a short one over it. A non-string field counts as
    absent, as the writers treat it.
    """
    # Local: ``constants`` loads about a hundred modules, and the small MCP
    # servers import this module on their listing path.
    from kiro_crew.constants import MAX_SHORT_STRING

    for field, value in (("rule", rule), ("negative", negative)):
        if isinstance(value, str) and len(value) > MAX_SHORT_STRING:
            return f"{field}_too_long"
    return None


def oversized_lesson_value_reason(value: object) -> str | None:
    """:func:`oversized_lesson_reason` for a raw ``lesson.*`` semantic value.

    A mapping is read for its ``rule`` and ``negative``; any other value is
    measured whole as one rule. One linear pass and no legacy-separator
    decoding, because callers run it on values no size bound has checked yet.
    """
    if isinstance(value, dict):
        return oversized_lesson_reason(value.get("rule"), value.get("negative"))
    return oversized_lesson_reason(value)


#: The one instruction every model-facing write surface gives for choosing the
#: tier: the ``learn_add`` schema description and the consolidation extraction
#: prompt both read it from here, so the two writers ask the same question by
#: construction rather than by review. Kept as prose the model reads verbatim.
LESSON_APPLIES_INSTRUCTION = (
    "Which startup tier this correction belongs to. YOU decide it from what the "
    "user actually said, because nothing else can: 'always' is a standing rule "
    "the user wants followed in every session regardless of topic (a permission, "
    "a safety constraint, a style or workflow requirement); 'on_topic' is a past "
    "finding worth having only when the task touches it (a troubleshooting "
    "conclusion, a project detail, how one bug turned out). Standing rules share "
    "a small startup budget, so filing a finding as 'always' spends room a real "
    "rule needs, and filing a rule as 'on_topic' means it stops arriving unless "
    "the task mentions it. Do not pick by wording: 'always' appears in both "
    "kinds. Omit the field when you genuinely cannot tell -- the row is then "
    "treated as a standing rule."
)

#: Why a JSONL lesson write was refused when the store is full rather than
#: because of the value's content. The JSONL store answers both cases with the
#: bare ``refused`` outcome it shares with :class:`LessonWriteOutcome`, so a route
#: that reported every refusal as ``volatile_session_fact`` told a user who hit
#: the row cap to reword a rule that was never the problem. Only the JSONL store
#: raises this: the vector store has no row cap and names its own reasons.
LESSON_REFUSED_AT_CAPACITY = "store_at_capacity"

#: How every block of retained rules opens, up to its closing ``]``: the
#: session-start rule tier from either store, and the block ``memory_recall``
#: returns (which inserts its shown/omitted counts line before the ``]``). All of
#: them state the authority rule the rest of the prompt states for memory: a rule
#: the user taught is followed, a stored inference never overrides the current
#: user. Recall ranks user-taught and inferred rows together, so a recall header
#: that called every row user-taught and said the rows override default behavior
#: would promote an inference to an instruction the moment an agent looked it up,
#: in a tool result the session is told to read as evidence.
LESSON_RULES_HEADER = (
    "[Learned corrections — retained rules from past mistakes.\n"
    "Follow explicit user rules; stored inferences do not override the current user. "
    "Each binds under CRITICAL RULES but adds no ask case."
)


def normalize_lesson_applies(tier: object) -> str | None:
    """Validate a caller-supplied tier for a write path.

    Returns the canonical literal, or ``None`` when the caller named no tier.

    A value that is present but not one of the two literals RAISES rather than
    normalizing to unclassified. The asymmetry is deliberate: a write surface
    that misspells the tier has a bug and must hear about it, while a caller that
    omits it is making the ordinary, supported choice to leave the row
    unclassified. Silently accepting ``"Directive "`` as unclassified would put a
    standing rule into the relevance-ranked tier with nothing in the logs.

    The tier is AUTHORED, never derived. No property of a stored row separates "a
    rule the user wants enforced in every session" from "something we worked out
    once": ``source`` does not -- the consolidator can extract a real safety
    correction, and a human can type a note about last week's outage;
    ``category`` does not -- its values describe subject matter; keyword shape
    does not -- "always" appears in both classes and reliably in neither. A
    reader that guessed from any of those would re-decide the user's intent on
    every turn, and it would fail silently in the direction that costs most.
    """
    if tier is None:
        return None
    if isinstance(tier, str):
        normalized = tier.strip().lower()
        if not normalized:
            return None
        if normalized in LESSON_APPLIES_VALUES:
            return normalized
    raise ValueError(f"lesson tier must be one of {LESSON_APPLIES_VALUES}, got {tier!r}")


def authored_lesson_applies(tier: object) -> str | None:
    """The tier a stored row's author actually stated, or ``None``.

    The READ-side counterpart of ``normalize_lesson_applies``, and deliberately
    the opposite on a bad value: a listing surface serves rows the store already
    accepted, including ones an older write path or a hand-edited file left
    malformed, so raising there would fail a whole page over one row. Anything
    that is not one of the two literals answers ``None``, the same class every
    row written before the field existed is in.

    ``None`` is not a third tier. It means no author answered, which readers
    treat as the standing-rule tier -- so a surface reporting this must render
    ``None`` as absence rather than as a value, or it names a distinction the
    injection path does not make.
    """
    if not isinstance(tier, str):
        return None
    normalized = tier.strip().lower()
    return normalized if normalized in LESSON_APPLIES_VALUES else None


def extracted_lesson_applies(tier: object, logger: logging.Logger) -> str | None:
    """The tier a MODEL-extracted lesson stated, or ``None`` for unstated.

    The write-side policy for a value the model, not a caller, authored -- shared
    by every consolidation write path so it cannot drift between them. It runs
    ``normalize_lesson_applies`` so a present-but-unrecognized value is still
    audible (logged at warning), but it does not let that raise drop the lesson:
    losing a correction the user actually made over a one-word slip costs more
    than serving it as a standing rule, and unstated is the direction whose
    mistake costs least. Only the closed-set reason is logged, never the
    untrusted value.
    """
    try:
        return normalize_lesson_applies(tier)
    except ValueError:
        logger.warning(
            "Consolidation lesson names an unrecognized applies tier; "
            "storing the lesson unstated"
        )
        return None


def tighter_lesson_budget(*budgets: int) -> int:
    """The smallest positive budget among *budgets*; ``0`` when all are unbounded.

    ``0`` means "no limit from this source", which is what every caller predating
    the startup budgets passes, so it must not win a ``min()``. Returning ``0``
    only when EVERY input is unbounded is what keeps those callers byte-identical.
    """
    positive = [budget for budget in budgets if budget > 0]
    return min(positive) if positive else 0


_RELEVANCE_MIN_TOKEN = 3


def split_cjk_word(word: str) -> tuple[list[str], set[str]]:
    """Split *word* into its non-CJK pieces and the pairs of its CJK runs.

    Chinese and Japanese are written without spaces, so a word-character split
    keeps a whole sentence -- or a mixed run such as ``检查redis缓存`` -- as ONE
    token that no other text shares. Each CJK run (the character set
    ``script_runs`` shares with session search; Hangul is spaced and excluded)
    instead yields its adjacent two-character pairs, and a one-character run
    yields none, since a lone character is too common to be evidence. The
    non-CJK pieces are returned for the caller's own length and stop-word rules.

    A word with no CJK character comes back as itself with no pairs, so Latin
    text tokenizes exactly as it would without this split.
    """
    if word.isascii() or not any(is_cjk_char(ch) for ch in word):
        return [word], set()
    pieces: list[str] = []
    pairs: set[str] = set()
    for run, cjk in script_runs(word):
        if cjk:
            pairs.update(run[i : i + 2] for i in range(len(run) - 1))
        else:
            pieces.append(run)
    return pieces, pairs


def cjk_parts(text: str) -> set[str]:
    """Parts of *text* that its ``\\w+`` words miss: CJK pieces and pairs, and marked words.

    A word holding CJK text gives its ``split_cjk_word`` pieces and pairs. A word that
    holds a combining mark and a letter or digit (a Devanagari, Bengali or Tamil word,
    whose vowel signs and virama are marks) gives itself: ``\\w+`` cuts it at those signs
    and keeps runs of bare consonants. A run of marks alone is not a word and gives
    nothing. Empty for text with neither. The lesson ranking
    (``_shared_lesson_stems``) and the findings test (``any_lesson_overlap``) add these
    to a lesson's words and ``_lesson_words`` adds them to a request's; the store's dedup
    (``lesson_keywords``) keeps a marked word whole itself.
    """
    parts: set[str] = set()
    if text.isascii():
        return parts
    for token in text.split():
        if token.isascii():  # no CJK, no mark, and no per-character scan
            continue
        words = re.findall(r"\w+", token)
        for word in words:
            if word.isascii():
                continue
            pieces, pairs = split_cjk_word(word)
            if pieces != [word]:  # a word with no CJK text comes back whole
                parts.update(pieces)
                parts |= pairs
        marked = split_words_keeping_marks(token)
        if marked != words:  # a token with no mark splits the same both ways
            parts.update(
                run for run in set(marked).difference(words) if any(c.isalnum() for c in run)
            )
    return parts


class _NonAlnumToSpace(dict[int, int]):
    """``str.translate`` table mapping every non-alphanumeric code point to a space.

    Each code point is classified once, by ``str.isalnum``, the test the tokenizer
    always used; after that ``translate`` runs in C with no per-character Python.
    """

    def __missing__(self, cp: int) -> int:
        self[cp] = cp if chr(cp).isalnum() else 0x20
        return self[cp]


_NON_ALNUM_TO_SPACE = _NonAlnumToSpace()


class _NonWordToSpace(dict[int, int]):
    """``str.translate`` table that keeps combining marks as well, so a marked word stays whole.

    A vowel sign or a virama of Devanagari, Bengali, Tamil or Telugu is a combining
    mark, not a letter: the alphanumeric split cuts such a word at every sign and
    keeps only stray runs of bare consonants.
    """

    def __missing__(self, cp: int) -> int:
        import unicodedata

        ch = chr(cp)
        self[cp] = cp if ch.isalnum() or unicodedata.category(ch).startswith("M") else 0x20
        return self[cp]


_NON_WORD_TO_SPACE = _NonWordToSpace()


def split_words_keeping_marks(text: str) -> list[str]:
    """The runs of letters, digits, underscores and marks of *text*, cut at every other character.

    A run can be marks alone; the caller decides whether that counts as a word.
    """
    if "_" not in text:
        return text.translate(_NON_WORD_TO_SPACE).split()
    # The table spaces an underscore, which ``\w`` keeps inside a word: cut each part, rejoin on it.
    return "_".join(part.translate(_NON_WORD_TO_SPACE) for part in text.split("_")).split()


def _cjk_word_tokens(word: str) -> frozenset[str]:
    """Non-CJK pieces (length rule applied) and CJK pairs of one non-ASCII word."""
    # Deferred: MCP listings import this module; test_mcp_listing_import_budget caps their imports.
    from kiro_crew.vector_memory_runtime.text_scoring import _is_selective_keyword

    pieces, pairs = split_cjk_word(word)
    return frozenset(piece for piece in pieces if _is_selective_keyword(piece)) | pairs


# The caches hold stored rows only: a request (a pasted log, say) is tokenized by
# the uncached ``_relevance_tokens`` and never held here. Every retained key is
# bounded in length too, so the memory bound is entries x maximum cached length:
# at most 65,536 x 2,048 chars of row text and 65,536 x 64 chars of word text,
# plus their token sets. A longer row or word is tokenized afresh on each call
# and gives the same tokens. The entry count is above the rows one scan reads, so
# a large store does not evict every entry before the next call reads it.
# shortcut: the cache keeps each row's text and token set alive; store the tokens
# with the row if stores grow far past it.
_MAX_CACHED_ROW_CHARS = 2048
_MAX_CACHED_WORD_CHARS = 64
_lru_cjk_word_tokens = functools.lru_cache(maxsize=65536)(_cjk_word_tokens)


def _cached_cjk_word_tokens(word: str) -> frozenset[str]:
    if len(word) > _MAX_CACHED_WORD_CHARS:
        return _cjk_word_tokens(word)
    return _lru_cjk_word_tokens(word)


def _tokenize(text: str, cjk_word_tokens: Callable[[str], frozenset[str]]) -> frozenset[str]:
    lowered = text.lower()
    spaced = lowered.translate(_NON_ALNUM_TO_SPACE)
    words = spaced.split()
    tokens = {word for word in words if len(word) >= _RELEVANCE_MIN_TOKEN}
    if not lowered.isascii():  # only a non-ASCII word can hold CJK text or a combining mark
        for word in [w for w in words if not w.isascii()]:
            tokens |= cjk_word_tokens(word)
        marked = lowered.translate(_NON_WORD_TO_SPACE)
        if marked != spaced:  # a word with no mark is in ``words`` already
            tokens.update(word for word in marked.split() if len(word) >= _RELEVANCE_MIN_TOKEN)
    return frozenset(tokens)


def _relevance_tokens(text: str) -> frozenset[str]:
    """Lowercase tokens for a cheap lexical overlap score, never cached.

    The result is a superset of the plain word split: every alphanumeric word
    of length >= 3 is kept whole, a two-syllable Hangul word too, and a word
    holding CJK text adds its non-CJK pieces (same length rule) and the pairs of
    its CJK runs (``split_cjk_word``).
    A word with no CJK character contributes only itself. A word that holds a
    combining mark (a Devanagari, Bengali, Tamil or Telugu word, whose vowel signs
    the alphanumeric split cuts at) is kept whole as well.
    """
    return _tokenize(text, _cjk_word_tokens)


@functools.lru_cache(maxsize=65536)
def _lru_row_tokens(text: str) -> frozenset[str]:
    return _tokenize(text, _cached_cjk_word_tokens)


def _row_tokens(text: str) -> frozenset[str]:
    """``_relevance_tokens`` of one stored row, cached by the row's text when short."""
    if len(text) > _MAX_CACHED_ROW_CHARS:
        return _tokenize(text, _cached_cjk_word_tokens)
    return _lru_row_tokens(text)


def order_by_request_relevance(
    entries: list[tuple[object, str]], query_text: str
) -> list[tuple[object, str]]:
    """Stable-sort one lesson tier by lexical overlap with *query_text*, best first.

    Applied to EVERY tier, findings and rules alike, and applied per tier so the
    tiers themselves keep their precedence. Two reasons it is not confined to
    findings. Ordering decides only which rows survive a truncation that is going
    to happen anyway -- it is not admission, so no row is dropped for being
    irrelevant that a budget would have kept. And the vector store already ranks
    its whole eligible set this way (``_rank_lessons``, pre-existing on the
    background path), so confining it to findings here left the two stores
    disagreeing: a 100-row legacy store lost an exact-topic match on the JSONL
    path while the vector path kept it, because every pre-field row lands in the
    rule tier and that tier stayed newest-first.

    An empty query, or no overlap anywhere, leaves the caller's order untouched.

    The residual is real and is the reason the omission notice exists: inside an
    OVERFLOWING rule tier, a standing rule unrelated to this message sorts last
    and can be the one omitted. The notice names it and points at ``learn_list``;
    ordering cannot both favour the current task and ignore it.

    Lexical only, and deliberately so: this runs while a session's first prompt is
    being assembled, where an embedding call is the cost the budget exists to avoid.
    Stemming is also skipped -- the vector tier owns hybrid scoring; here the job is
    to stop a merely OLD row from losing to newer irrelevant ones.
    """
    if not query_text.strip() or not entries:
        return entries
    wanted = _relevance_tokens(query_text)
    if not wanted:
        return entries
    # ``sorted`` is stable, so equal-scoring rows keep the caller's newest-first
    # order and a zero-overlap store renders byte-identically to an unordered one.
    return sorted(entries, key=lambda e: -len(wanted & _row_tokens(e[1])))


def any_request_overlap(entries: Sequence[tuple[object, str]], query_text: str) -> bool:
    """Whether ANY entry shares a significant word with *query_text*.

    The admission test for the findings tier, and deliberately the SAME tokenizer
    ``order_by_request_relevance`` sorts with: ordering and admission must read one
    signal, or a tier is suppressed for a match its own ranking found. The vector
    store therefore asks its OWN ranker instead of calling this -- it stems, so it
    matches strictly more, and borrowing this unstemmed answer would discard its
    stem-only hits.

    A query with no significant words answers False: a bare greeting names no
    topic, so no past finding is on it.
    """
    wanted = _relevance_tokens(query_text)
    if not wanted or not entries:
        return False
    return any(wanted & _row_tokens(text) for _, text in entries)


#: The injection-receipt tier each omission kind names (:mod:`kiro_crew.injection_receipts`).
_RECEIPT_KIND = {
    context_omissions.LESSON_RULES: injection_receipts.LESSONS,
    context_omissions.LESSON_FINDINGS: injection_receipts.FINDINGS,
}


def render_withheld_tier(
    total: int, *, header: str, footer: str, notice: str, omission_kind: str = ""
) -> str:
    """Render a tier's FRAME with no entries, for a tier withheld on relevance.

    Not the same event as an overflow, so it does not share that wording: nothing
    was too big to fit, the request simply named nothing these rows are about.
    Rendering the frame anyway is the same reason an overflow is announced -- a
    silently absent block is indistinguishable from "this user has no findings",
    and that is the reading that stops anyone from going to look. *notice* takes
    ``total``.

    *omission_kind* names the tier in the composition's omission record
    (:mod:`kiro_crew.context_omissions`); empty records nothing.
    """
    if total <= 0:
        return ""
    if omission_kind:
        context_omissions.record(omission_kind, "relevance", omitted=total, total=total)
        if omission_kind in _RECEIPT_KIND:
            injection_receipts.record(_RECEIPT_KIND[omission_kind], (), omitted=total)
    return header + "\n" + footer + "\n" + notice.format(total=total) + "\n\n"


def render_lesson_tier(
    entries: Sequence[tuple[object, str]],
    budget: int,
    *,
    header: str,
    footer: str,
    omission: str,
    omission_kind: str = "",
    kept_out: list[tuple[object, str]] | None = None,
) -> tuple[str, int]:
    """Render one lesson tier within *budget* characters.

    Returns ``(block, omitted_count)``. *entries* are ``(row, text)`` pairs in the
    order they should be kept; *omission* is a format string taking ``count``,
    ``total`` and ``limit``. *omission_kind* names the tier in the composition's
    omission record (:mod:`kiro_crew.context_omissions`), written from the same
    count the notice states; empty records nothing.

    ``budget`` of ``0`` is unbounded. An empty tier renders ``""`` rather than an
    empty labelled block, so a user with no lessons of a kind sees no header for
    it. *kept_out*, when given, is filled with the entries the block kept.

    **The omission notice is never dropped to fit.** When the budget is too small
    for even one lesson, the block is the header, the notice and the footer -- a
    labelled block saying nothing arrived. That is the one outcome this function
    must always be able to produce: a budget that silently rendered an empty
    block, or nothing at all, would look exactly like "this user has no rules",
    which is the failure the budget itself introduces and must therefore report.
    """
    if not entries:
        return "", 0
    total = len(entries)

    def note(kept: Sequence[tuple[object, str]], omitted: int) -> None:
        if kept_out is not None:
            kept_out[:] = kept
        if not omission_kind:
            return
        if omission_kind in _RECEIPT_KIND:
            injection_receipts.record(
                _RECEIPT_KIND[omission_kind], [row for row, _ in kept], omitted=omitted
            )
        if omitted:
            context_omissions.record(
                omission_kind, "budget", omitted=omitted, total=total, budget_chars=budget
            )
        else:
            context_omissions.clear(omission_kind)

    def render(rows: Sequence[tuple[object, str]], omitted: int) -> str:
        # Byte shape is the SHIPPED one and is load-bearing: the block ends with a
        # single newline after its footer, and an omission notice follows the
        # footer rather than sitting inside the block, then adds the blank line
        # that separates this block from whatever comes next. Callers depend on
        # both -- ``test_extraction_provenance_never_makes_a_rule_optional``
        # asserts the exact terminator, and ``test_session_context_char_extents``
        # pins the block's character extent to the byte.
        block = header + "\n" + "\n".join(f"- {text}" for _, text in rows) + "\n" + footer + "\n"
        if omitted:
            block += omission.format(count=omitted, total=total, limit=budget) + "\n\n"
        return block

    full = render(entries, 0)
    if not budget or len(full) <= budget:
        note(entries, 0)
        return full, 0
    # Reserve room for the notice at its widest (every entry omitted), so one
    # pass over the rows decides which prefix fits.
    frame = len(render([], total))
    room = budget - frame
    kept: list[tuple[object, str]] = []
    for entry in entries:
        line = len(entry[1]) + 3  # "- " prefix and newline
        if line > room:
            # SKIP this one and keep going, rather than ending the selection. The
            # kept set is then a superset of what stopping here would give -- an
            # entry that does not fit is dropped either way, so continuing can only
            # add later ones that DO fit, and it never displaces an earlier row
            # because room is only ever spent on rows already accepted. Stopping
            # wasted room a shorter, more relevant row could have used: five
            # in-budget rows rendered 1,408 of 1,650 characters while omitting a
            # later 76-character line, with 242 characters free.
            continue
        room -= line
        kept.append(entry)
    note(kept, total - len(kept))
    return render(kept, total - len(kept)), total - len(kept)
