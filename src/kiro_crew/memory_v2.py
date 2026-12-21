"""Versioned retrieval policy for private member memory, never global V1.

The cosine cuts are precision-first operating points from the committed
50-topic Qwen3 admission experiment. They are provisional and model-dependent,
not universal semantic boundaries. Lexical recovery and age-neutral ranking
are explicit policies, not claimed measurements from that experiment.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Collection, Iterable
from typing import Final

from kiro_crew.sentence_marks import (
    SPACED_FULL_STOPS,
    SPACED_QUESTION_MARKS,
    SPACELESS_SENTENCE_ENDS,
)

ALGORITHM_VERSION: Final = "member-v2"
SHORT_COSINE_FLOOR: Final = 0.62
LONG_COSINE_FLOOR: Final = 0.57
# A query embedded with the model's query instruction (Qwen3-Embedding) lands on
# a lower cosine scale, so it has its own floors: on the memory recall dev set,
# each keeps the plain floor's recall with higher precision (short 0.471 -> 0.508,
# long 0.589 -> 0.739). Evidence: docs/system-specs/modules/memory-skills-hooks.md.
INSTRUCTED_SHORT_COSINE_FLOOR: Final = 0.55
INSTRUCTED_LONG_COSINE_FLOOR: Final = 0.57
LONG_TEXT_CHARS: Final = 300

# Function words do not constitute evidence about a task. CJK text is also
# segmented into adjacent pairs: Python's \w otherwise treats a whole Chinese
# sentence as one word, defeating keyword recovery when the model is absent.
_STOP_WORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has "
    "have how i if in into is it its me my of on or our please should that the "
    "their them there these they this to us was we were what when where which "
    "who why will with would you your about tell use using used one he ok".split()
)
_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]+")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


class _IndicWordTable(dict[int, int]):
    """``str.translate`` table keeping letters, digits and the combining marks of the Indic
    scripts (Devanagari to Sinhala, which space their words); any other character splits.
    ``lesson_validation``'s table keeps every mark: here a Thai run would be one sentence."""

    def __missing__(self, cp: int) -> int:
        char = chr(cp)
        self[cp] = mapped = cp if char.isalnum() or _is_indic_mark(char) else 0x20
        return mapped


def _is_indic_mark(char: str) -> bool:
    """A mark of the Indic scripts: a vowel sign, a virama or a nukta. Most vowel signs
    have combining class 0, so ``unicodedata.combining`` does not count them."""
    return "\u0900" <= char <= "\u0dff" and unicodedata.category(char)[0] == "M"


_INDIC_WORD = _IndicWordTable()
_INDIC = re.compile(r"[\u0900-\u0dff]")
#: A zero-width joiner or non-joiner after an Indic letter shapes it (a Sinhala conjunct), unless
#: a letter of another script follows.
_INDIC_JOINER = re.compile(r"(?<=[\u0900-\u0dff])[\u200c\u200d](?![^\W\u0900-\u0dff])")
#: An Indic word of one or two code points, digits aside: mostly a postposition, an
#: auxiliary or a question word ("है", "की", "कब"), which most sentences share.
_SHORT_INDIC = re.compile(r"(?!\d+$)[\u0900-\u0dff]{1,2}")
_SPACED_WORD = re.compile(r"\S+")


def is_indic_term(term: str) -> bool:
    """Whether *term* holds an Indic character: FTS5's unicode61 cuts such a word at each
    vowel sign, so a reader matches it as a whole word of a text's own :func:`terms`
    (:func:`holds_term`) rather than as a phrase of its letters."""
    return bool(_INDIC.search(term))


def _cjk_pairs(run: str) -> list[str]:
    """The overlapping two-character pairs of one CJK *run*; a one-character run whole."""
    if len(run) == 1:
        return [run]
    return [run[i : i + 2] for i in range(len(run) - 1)]


def split_cjk(words: list[str]) -> list[str]:
    """*words* with each CJK run inside a word replaced by its pairs, as :func:`terms`
    splits it. A word without CJK stays as it is; the rest of a word that holds CJK
    stays together, and a rest of punctuation alone (``，`` between two runs) is dropped.

    ``lesson_validation.split_cjk_word`` differs on purpose: lesson ranking leaves out
    Hangul and lone characters. This one matches the recall word side."""
    result: list[str] = []
    for word in words:
        runs = list(_CJK.finditer(word))
        if not runs:
            result.append(word)
            continue
        start = 0
        for match in runs:
            result.extend(_rest(word[start : match.start()]))
            result.extend(_cjk_pairs(match.group()))
            start = match.end()
        result.extend(_rest(word[start:]))
    return result


def _rest(piece: str) -> list[str]:
    return [piece] if any(char.isalnum() for char in piece) else []


def spellings(text: str, *, marked_words: bool = True) -> dict[str, set[str]]:
    """Each term of *text* that ``str.lower()`` spells apart from a piece of *text* as
    typed, with the pieces that spell it: "Straße" for ``strasse``, "ＡＰＩ" for ``api``,
    "ｶﾀ" for ``カタ``, and "Μαΐου" for both ``μαι`` and ``ου``.

    A piece is a word (a run of characters whose NFKC + casefold holds a letter or a
    digit and no CJK) or a pair of adjacent characters in a CJK run, each character read
    with the marks it carries ("ｶ" with "ﾞ" reads as "ガ"). :func:`terms` folds each
    piece on its own, so a piece spells exactly the terms of its own fold: both of
    "Μαΐου", whose casefold cuts it in two ("ΐ" is "ι" and two marks), and all four of
    "㍿の" ("株式会社の"). A CJK pair spells only CJK terms, a word only the others.
    *marked_words* is :func:`terms`'s."""
    wanted = terms(text, marked_words=marked_words)
    result: dict[str, set[str]] = {}
    for cjk, piece in _typed_pieces(text):
        for term in terms(piece, marked_words=marked_words) & wanted:
            if piece.lower() != term and bool(_CJK.search(term)) == cjk:
                result.setdefault(term, set()).add(piece)
    return result


def _typed_pieces(text: str) -> list[tuple[bool, str]]:
    units: list[str] = []
    for char in text:
        if units and _carries(units[-1], char):
            units[-1] += char
        else:
            units.append(char)
    pieces: list[tuple[bool, str]] = []
    for kind, group in itertools.groupby(units, key=_unit_kind):
        run = list(group)
        if kind == "cjk":
            pieces.extend((True, "".join(run[i : i + 2])) for i in range(max(1, len(run) - 1)))
        elif kind == "word":
            pieces.append((False, "".join(run)))
    return pieces


def _carries(unit: str, char: str) -> bool:
    """Whether *char* is a mark *unit* carries: a combining mark, or one NFKC composes
    into it (a half-width voicing mark)."""
    if unicodedata.combining(char):
        return True
    joined, apart = (unicodedata.normalize("NFKC", part) for part in (unit + char, unit))
    return len(joined) < len(apart) + len(unicodedata.normalize("NFKC", char))


def _unit_kind(unit: str) -> str | None:
    form = unicodedata.normalize("NFKC", unit).casefold()
    if _CJK.search(form):
        return "cjk"
    return "word" if _WORD.search(form) else None


def terms(text: str, *, marked_words: bool = True) -> frozenset[str]:
    """Return normalized task terms, including CJK pairs, identifier parts and each Indic
    word whole (a Latin letter or digit glued to one stays in it); with *marked_words*
    false, the alphanumeric split (and no Indic floor)."""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    result: set[str] = set()
    for run in _CJK.findall(normalized):
        result.update(_cjk_pairs(run))
    without_cjk = _CJK.sub(" ", normalized)
    if marked_words and _INDIC.search(without_cjk):
        # An Indic word with a vowel sign or virama counts whole, not as the letters
        # ``\w`` cuts it into, and any Indic word from three code points on.
        tokens = _INDIC_JOINER.sub("", without_cjk).translate(_INDIC_WORD).split()
        words = [w for w in tokens if not _SHORT_INDIC.fullmatch(w)]
    else:
        words = _WORD.findall(without_cjk)
    result.update(
        token for token in words if token not in _STOP_WORDS and (len(token) > 1 or token.isdigit())
    )
    return frozenset(result)


#: How many terms the row-terms cache holds, over every store in the process (each
#: entry counts its terms plus ROW_TERMS_ENTRY_COST for the entry itself). Recall
#: checks every live row of a store against the query, so without the cache each
#: call tokenizes the whole store again (about a second for 20,000 rows) while
#: holding the interpreter lock, and parallel recalls queue behind each other. The
#: bound is a term count, not bytes: a store of 20,525 rows (about 37 terms a row)
#: holds about 10 MB, and 6 million is about 110,000 such rows. A term no other row
#: shares costs its own string, so rows full of long unique tokens cost more per
#: term. Past the bound the least recently used rows are tokenized again on their
#: next scan.
ROW_TERMS_BUDGET: Final = 6_000_000
#: Distinct terms the cache's own vocabulary shares between rows (36,522 for the
#: 20,525-row store). Past this it starts again empty: rows cached before keep their
#: strings, and later rows share among themselves, so memory stays bounded either way.
ROW_TERMS_VOCAB_MAX: Final = 500_000
#: An entry's own cost in terms: its key, tuple and order node are about 150 bytes.
ROW_TERMS_ENTRY_COST: Final = 16
_RowTerms = OrderedDict[bytes, tuple[str, ...]]
_row_terms_cache: _RowTerms = OrderedDict()  # process-cache-ok: pure terms() memo by digest
_row_terms_vocab: dict[str, str] = {}  # process-cache-ok: shares the memo's strings
_row_terms_size = 0
_row_terms_lock = threading.Lock()


def _row_terms(text: str) -> tuple[str, ...]:
    """:func:`terms` of a stored row's text, kept by a digest of that text.

    Keyed by content, so a row whose text changes is a miss and its old entry ages
    out. The key is a 16-byte digest rather than the text, so the row text itself is
    not kept. The value is a tuple whose strings come from the cache's own
    vocabulary, so a term many rows share is stored once (11 MB instead of 45 MB for
    20,525 rows). Not ``sys.intern``: on some CPython 3.12 builds an interned string is
    immortal, so evicting a row would free none of its terms.
    """
    global _row_terms_size
    digest = hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).digest()
    with _row_terms_lock:
        found = _row_terms_cache.get(digest)
        if found is not None:
            _row_terms_cache.move_to_end(digest)
            return found
    fresh = terms(text)
    with _row_terms_lock:
        if len(_row_terms_vocab) > ROW_TERMS_VOCAB_MAX:
            _row_terms_vocab.clear()
        found = tuple(_row_terms_vocab.setdefault(term, term) for term in fresh)
        if digest not in _row_terms_cache:
            _row_terms_cache[digest] = found
            _row_terms_size += len(found) + ROW_TERMS_ENTRY_COST
        while _row_terms_size > ROW_TERMS_BUDGET and _row_terms_cache:
            _row_terms_size -= len(_row_terms_cache.popitem(last=False)[1]) + ROW_TERMS_ENTRY_COST
    return found


def holds_term(text: str, term: str) -> bool:
    """Whether *term* is one of :func:`terms` of *text*, so a whole word of it however
    *text* writes that word: NFKC writes a nukta letter or a vowel sign whole or in parts
    one way, a joiner inside an Indic word is dropped, and casefold folds case. Read
    through the row-terms cache, keyed by *text*. No other character folds into an Indic
    one, so a *text* without one holds no Indic *term* and is not cut for it."""
    if _INDIC.search(term) and not _INDIC.search(text):
        return False
    return term in _row_terms(text)


def indic_word_at(text: str, wanted: Collection[str]) -> int:
    """Where the first space-delimited word of *text* whose :func:`terms` hold one of the
    Indic terms *wanted* starts, or -1. Each distinct word is read once, and only one
    holding an Indic character (no other character folds into one)."""
    held = {term for term in wanted if holds_term(text, term)}
    read: dict[str, bool] = {}
    for word in _SPACED_WORD.finditer(text) if held else ():
        found = read.get(word[0])
        if found is None:
            found = read[word[0]] = bool(_INDIC.search(word[0])) and not held.isdisjoint(
                terms(word[0])
            )
        if found:
            return word.start()
    return -1


def visible_json(value_json: str) -> str:
    """A stored value as JSON text for bounded prompt rendering, non-ASCII letters written as
    themselves. Word matching reads :func:`visible_text`."""
    try:
        return json.dumps(json.loads(value_json), ensure_ascii=False)
    except (ValueError, TypeError, RecursionError):
        return str(value_json)


#: The character after a backslash in a JSON string escape, and what the pair stands for.
_JSON_ESCAPED = {'"': '"', "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_HEX_DIGITS = "0123456789abcdefABCDEF"


def decode_json_escapes(text: str) -> str:
    """*text* with each JSON string escape decoded in place; any other backslash stays.

    The text is cut at every backslash and read left to right: an empty piece is an
    escaped backslash, whose following piece is plain text; any other piece opens
    with the character its backslash escapes.
    """
    parts = text.split("\\")
    out = [parts[0]]
    at, count = 1, len(parts)
    while at < count:
        part = parts[at]
        at += 1
        if not part:
            out.append("\\")
            if at < count:
                out.append(parts[at])
                at += 1
            continue
        char = _JSON_ESCAPED.get(part[0])
        if char is not None:
            out.append(char)
            out.append(part[1:])
        elif part[0] == "u" and len(part) >= 5 and not part[1:5].strip(_HEX_DIGITS):
            out.append(chr(int(part[1:5], 16)))
            out.append(part[5:])
        else:
            out.append("\\")
            out.append(part)
    return "".join(out)


def visible_text(value_json: str) -> str:
    """The text of a stored value that word matching reads: fact admission, the fact
    gate and the memory index.

    :func:`visible_json` writes the value with ``json.dumps`` again, so a line break,
    a tab or a control character is an escape in it and ``alpha\\nbravo`` reads as the
    words ``alpha`` and ``nbravo``. Each escape is decoded in place; case is left to
    the reader's own term rules.
    """
    text = visible_json(value_json)
    return decode_json_escapes(text) if "\\" in text else text


def lexical_evidence(query_terms: Iterable[str], text: str) -> tuple[list[str], float, bool]:
    """Admit a majority of meaningful query terms, requiring two when possible."""
    wanted = frozenset(query_terms)
    matched = sorted(wanted.intersection(_row_terms(text)))
    coverage = len(matched) / len(wanted) if wanted else 0.0
    enough = bool(wanted) and len(matched) >= min(2, len(wanted)) and coverage >= 0.5
    return matched, coverage, enough


def term_weights(
    query_terms: Iterable[str], matched_per_row: Iterable[Iterable[str]]
) -> dict[str, float]:
    """BM25's inverse document frequency of each query term over the rows being ranked.

    A term most of those rows hold (``bug`` in a store of bug reports) weighs little,
    and one few hold (a person's handle, a ticket id) weighs a lot, so the word that
    says which row is meant decides the lexical rank. Counted over the admitted rows
    only, so an index that names exactly those rows ranks them as the full scan does.
    """
    from kiro_crew.history_search import inverse_document_frequency

    wanted = frozenset(query_terms)
    rows = [frozenset(matched) for matched in matched_per_row]
    total = len(rows)
    weights = {}
    for term in wanted:
        held = sum(1 for matched in rows if term in matched)
        weights[term] = inverse_document_frequency(held, total)
    return weights


def weighted_coverage(weights: dict[str, float], matched: Iterable[str]) -> float:
    """The share of the query's :func:`term_weights` that a row's matched terms hold."""
    whole = sum(weights.values())
    if whole <= 0:
        return 0.0
    return round(sum(weights.get(term, 0.0) for term in set(matched)) / whole, 4)


def cosine_floor(text: str, *, instructed: bool = False) -> float:
    if instructed:
        long_text = len(text) > LONG_TEXT_CHARS
        return INSTRUCTED_LONG_COSINE_FLOOR if long_text else INSTRUCTED_SHORT_COSINE_FLOOR
    return LONG_COSINE_FLOOR if len(text) > LONG_TEXT_CHARS else SHORT_COSINE_FLOOR


def lowest_cosine_floor(*, instructed: bool = False) -> float:
    """The lowest cosine any row is admitted on for a query embedded this way,
    over every text length: what a candidate search must reach."""
    if instructed:
        return min(INSTRUCTED_SHORT_COSINE_FLOOR, INSTRUCTED_LONG_COSINE_FLOOR)
    return min(SHORT_COSINE_FLOOR, LONG_COSINE_FLOOR)


def relevance_evidence(
    query_terms: Iterable[str], text: str, cosine: float | None, *, instructed: bool = False
) -> dict:
    """A serializable explanation for both admission and rejection.

    *instructed* says the query was embedded with the model's query instruction,
    which selects that scale's floors.
    """
    matched, coverage, keyword_match = lexical_evidence(query_terms, text)
    floor = cosine_floor(text, instructed=instructed)
    semantic_match = cosine is not None and math.isfinite(cosine) and cosine >= floor
    if semantic_match and keyword_match:
        reason = "semantic_and_keyword"
    elif semantic_match:
        reason = "semantic_match"
    elif keyword_match:
        reason = "keyword_match"
    else:
        reason = "insufficient_relevance"
    return {
        "algorithm": ALGORITHM_VERSION,
        "admitted": semantic_match or keyword_match,
        "reason": reason,
        "cosine": round(cosine, 4) if cosine is not None and math.isfinite(cosine) else None,
        "cosine_floor": floor,
        "query_instructed": instructed,
        "matched_terms": matched,
        "query_coverage": round(coverage, 4),
    }


SESSION_AFFINITY_BOOST: Final = 0.10
# Same hyperbolic shape as history_search.py, but 7 days, not 30: that boost ranks
# whole past sessions, while this one ranks individual memories within a recall.
RECENCY_HALF_WEIGHT_DAYS: Final = 7.0


def rank_score(
    evidence: dict,
    *,
    importance: float,
    same_session: bool = False,
    session_affinity: float = 0.0,
    recency_boost: float = 0.0,
    age_days: float | None = None,
) -> float:
    """Rank member memory by relevance, importance, and optional boosts.

    Session affinity (opt-in via config ``memory.session_affinity``): when
    ``same_session`` is True the entry originated in the current conversation,
    so it receives a small additive boost capped at ``SESSION_AFFINITY_BOOST``.
    This makes "rerun the report" in a trading session prefer the
    trading-report memory over an identically-worded project-status memory.
    The boost is a flat lift, not a tie-break: it can rank a same-session
    entry above one from another session that scores up to the boost higher.
    Disabled by default (``session_affinity=0``).

    Recency (opt-in via config ``memory.recency_boost``): a bounded
    multiplicative boost (max ``recency_boost``, falling off hyperbolically:
    half at ``RECENCY_HALF_WEIGHT_DAYS``, a third at twice that). Disabled by default (``recency_boost=0``),
    respecting the deliberate age-neutral design. Enable it for workflows
    where recent context matters more than historical accuracy. When enabled,
    a recent entry can outrank an older one that scores up to
    ``1 + recency_boost`` times higher.
    """
    cosine = max(0.0, evidence["cosine"] or 0.0)
    lexical = evidence.get("weighted_coverage", evidence["query_coverage"])
    # A row awaiting embedding still competes through the lexical channel, but
    # it cannot claim the semantic channel it has not been measured on. Applying
    # the same weights to both populations prevents missing-vector state alone
    # from promoting a weaker lexical match over stronger cosine evidence.
    relevance = 0.7 * cosine + 0.3 * lexical
    base = relevance * (0.85 + 0.15 * importance)
    # Recency: opt-in multiplicative boost, bounded to (1.0, 1.0 + recency_boost].
    # Applied to relevance*importance BEFORE affinity so the setting cannot
    # amplify the affinity lift (the Opus 5.5 review caught the original order).
    if recency_boost > 0 and age_days is not None and age_days >= 0:
        base *= 1.0 + recency_boost / (1.0 + age_days / RECENCY_HALF_WEIGHT_DAYS)
    # Session affinity: flat additive AFTER recency so it is truly independent
    # of the recency knob — it adds exactly the configured amount regardless.
    if same_session and session_affinity > 0:
        base += min(session_affinity, SESSION_AFFINITY_BOOST)
    return round(base, 4)


#: Where a supersession clause ends: a ! or ? (and the Arabic ؟) with or without a
#: space, a semicolon, a line break, a spaceless sentence end, or a . (and the danda
#: and Urdu full stop) before whitespace.
_CLAUSE_END = re.compile(
    rf"[!?{SPACED_QUESTION_MARKS};\n" rf"{SPACELESS_SENTENCE_ENDS}；]|[.{SPACED_FULL_STOPS}]\s+"
)

#: Each quotation mark that opens a quotation, and the mark that closes it.
_QUOTE_PAIRS: Final = {'"': '"', "“": "”", "「": "」", "『": "』"}
_QUOTE_OPENERS: Final = {close: opener for opener, close in _QUOTE_PAIRS.items()}


def _quotation_spans(text: str) -> list[tuple[int, int]]:
    """``(open, close)`` indexes of each closed quotation in *text*.

    An opener with no closer after it is not a quotation, so a stray quote leaves the
    rest of the text as it is. shortcut: straight quotes pair in order, so two inch
    marks read as one quotation and keep the text between them whole, which can only
    keep a row; track the quote's context if that ever retains too much.
    """
    spans = []
    open_at: dict[str, list[int]] = {opener: [] for opener in _QUOTE_PAIRS}
    for index, char in enumerate(text):
        if char == '"' and open_at['"']:
            spans.append((open_at['"'].pop(), index))
        elif char in _QUOTE_PAIRS:
            open_at[char].append(index)
        elif char in _QUOTE_OPENERS and open_at[_QUOTE_OPENERS[char]]:
            spans.append((open_at[_QUOTE_OPENERS[char]].pop(), index))
    return spans


def _clauses(text: str) -> list[str]:
    """*text* split at each clause end that is not inside a quotation.

    A quoted example is someone else's words, so a sentence inside it does not start
    a clause the writer asserts.
    """
    spans = _quotation_spans(text)
    clauses = []
    start = 0
    for end in _CLAUSE_END.finditer(text):
        if any(opened < end.start() < closed for opened, closed in spans):
            continue
        clauses.append(text[start : end.start()])
        start = end.end()
    clauses.append(text[start:])
    return clauses


def superseded_value_is_asserted(text: str, key: str, old_value: str) -> bool:
    """Conservative literal evidence; topic similarity alone never retires a row.

    Require an assignment naming the full semantic key at the start of a
    clause. A shared attribute ("color") does not identify the subject of
    pref.color: Bob's color can remain red after the owner's changes. Without
    this explicit key linkage, uncertain prose is deliberately retained.
    """
    needle = unicodedata.normalize("NFKC", old_value).strip().strip('"').casefold()
    subject = unicodedata.normalize("NFKC", key).strip().casefold()
    if not needle or "." not in subject or needle == subject:
        return False
    # The value must end where it is written, not merely at the next word char.
    # ``(?!\w)`` alone let a longer value that CONTINUES through a dot or hyphen
    # match its own prefix: old "3.11" matched an episode asserting "3.11.4",
    # retiring the row that states the NEW value. Reject a trailing word char
    # (the "redwood" case) and also a ``.``/``-`` that itself leads into an
    # alphanumeric (a version or identifier continuation), while still allowing a
    # sentence-ending ``.`` ("pref.color: red.").
    assignment = (
        r"^\s*"
        + re.escape(subject)
        + r"\s*(?::|=|\bis\b)\s*"
        + re.escape(needle)
        + r"(?![\w]|[.\-]\w)"
    )
    # A dot within pref.color is part of the subject, not a sentence boundary.
    for clause in _clauses(unicodedata.normalize("NFKC", text).casefold()):
        if re.search(r"\b(?:not|never|previously|formerly|old|historical|used to)\b", clause):
            continue
        if re.search(assignment, clause):
            return True
    return False
