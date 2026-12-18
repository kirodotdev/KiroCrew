"""Short names for the memory graph's topic clusters, made at layout build time.

Each cluster is named from the terms its memories share: their tags, the
namespace parts of their fact keys, and the words and two-word phrases of their
text. Terms are scored with class-based TF-IDF (c-TF-IDF, as BERTopic does: how
often a term is carried inside the cluster, against how often across all of
them), phrases and tags are preferred, and terms that look like a handle, an id
or a code are pushed down. When even the best term is weak, the cluster takes
the short title of its most typical memory instead. No model call.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import AbstractSet, Callable, Iterable, Mapping, Sequence

from kiro_crew.sentence_marks import SPACED_SENTENCE_ENDS, SPACELESS_SENTENCE_ENDS

#: A term must be carried by at least this share of a cluster's rows (and by
#: two rows) to name it: a term one memory carries names that memory.
MIN_SHARE = 0.05
#: Under this c-TF-IDF score the best term is weak, and the cluster is named by
#: its most typical memory's title instead.
WEAK_SCORE = 0.04
#: How much a tag or key namespace (curated by whoever wrote the memory), or a
#: two-word phrase, is preferred over a single word of free text.
TAG_WEIGHT = 3.0
PHRASE_WEIGHT = 1.0
#: A phrase from free text must be carried by this share of a cluster's rows:
#: a tag is chosen by a writer, a phrase only counts when the topic repeats it.
PHRASE_SHARE = 0.15
#: How much a term that looks like a handle, id or code, or names a bot or
#: person, is pushed down. Down, not out: a strong one can still win.
HANDLE_WEIGHT = 0.1
#: Words in a title taken from a memory.
TITLE_WORDS = 3
#: Characters kept of a title word in a script written with no space between
#: its words, where one run of letters can hold a whole sentence.
TITLE_CHARS = 10

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'_-]*[A-Za-z0-9]|[A-Za-z]")
_MENTION = re.compile(r"(?<![\w.])@([A-Za-z][\w.-]{1,30})")
_DIGIT = re.compile(r"\d")
_VOWEL = re.compile(r"[aeiouy]", re.IGNORECASE)
#: A clause ends at a sentence mark, a colon or semicolon before whitespace, at a
#: spaceless mark whatever follows, at a line break, at a spaced dash or at a comma
#: (a CJK one needs no space after it).
_CLAUSE = re.compile(
    rf"(?<=[.;:!?{SPACED_SENTENCE_ENDS}])\s+|(?<=[{SPACELESS_SENTENCE_ENDS}])\s*(?=\S)"
    r"|\n|\s[\u2014\u2013-]\s|,\s|[\u3001\uff0c]\s*"
)
_LEADING_STAMP = re.compile(
    r"^(?:\d[\d\-/:.,T ]*(?:\s?(?:[AP]M|UTC|GMT|Z|[A-Z][DS]T))?\s*[:\u2014\u2013-]?\s+)+"
)
#: Scripts written with no space between words: Thai, Lao, Myanmar, Khmer, the
#: kana with the iteration mark, and Han.
_SPACELESS = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
    "\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003134f"
)
_SPACELESS_LETTER = re.compile(f"[{_SPACELESS}]")
#: Characters no reader sees inside a word: the soft hyphen, the zero-width
#: joiners, the word joiners and the variation selectors.
_UNSEEN = re.compile("[\u00ad\u200c\u200d\u2060\ufeff\ufe00-\ufe0f\U000e0100-\U000e01ef]")

#: Words too common in memories to name a topic.
STOPWORDS = frozenset("""
    a about above after again against all also am an and any are as at be because been before being
    below between both but by can cannot could did do does doing done down during each few for from
    further get gets got had has have having he her here hers him his how i if in into is it its itself
    just like made make makes many may me might more most much must my no nor not now of off on once
    one only or other our out over own same she should so some such than that the their them then there
    these they this those through to too under until up upon us use used uses using very via was we
    were what when where which while who whom why will with would yet you your
    new now still already never always every without within across instead per etc eg ie
    user users memory memories note notes thing things way ways time times work works worked working
    run runs ran running make making first last next one two three see seen show shows shown
    """.split())


#: Words a name must not end (or start) with: function words, adverbs and verb
#: fragments that read as a cut sentence ("Check Runs Per", "... Rather").
DANGLING = frozenset("""
    a about above after again against all also am an and any are as at be because been before being
    below between both but by can cannot could did do does doing during each few for from further
    had has have having he her here hers him his how i if in into is it its itself just me might
    more most much must my no nor not now of off on once only or other our out over own same she
    should so some such than that the their them then there these they this those through to too
    under until up upon us very via was we were what when where which while who whom why will with
    would yet you your per rather versus toward towards onto unless whether either neither though
    although else maybe perhaps really quite even ever thus hence therefore however otherwise anyway
    besides instead already still never always every without within across etc
    chose closed kept stayed added removed said asked got went came put let ran found tried
    reverted reopened merged pushed failed passed fixed changed reported confirmed noted wrote
    don doesn didn isn wasn aren won can couldn shouldn wouldn haven hasn
    """.split())
#: Two terms join with "&" only when at least this share of the rows that carry
#: the rarer one carry both: two subjects of the same memories, not of two halves.
CO_SHARE = 0.5


def clean_term(term: str) -> str | None:
    """*term* without leading or trailing :data:`DANGLING` words (and, in a phrase,
    without a trailing past-tense verb); None when nothing that names a subject
    is left."""
    words = [w for w in re.split(r"[\s_]+", term) if w]
    while words and words[0].lower() in DANGLING:
        words = words[1:]
    while words and (
        words[-1].lower() in DANGLING or (len(words) > 1 and words[-1].lower().endswith("ed"))
    ):
        words = words[:-1]
    return " ".join(words) if words else None


def known_names(db_path: Path) -> set[str]:
    """Names of the bots that keep stores beside *db_path* (`memory_stores/
    member-<name>-<id>`), lower case: whole names (``kirocrew-captain``) and their
    last word (``captain``), which in a topic name read as a person, not a subject."""
    db_path = Path(db_path)
    roots = [db_path.parent / "memory_stores"]
    if db_path.parent.name.startswith("member-"):
        roots.append(db_path.parent.parent)
    out: set[str] = set()
    for root in roots:
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            m = re.fullmatch(r"member-(.+)-[0-9a-f]{32}", entry.name)
            if not m:
                continue
            slug = m.group(1).lower()
            out.add(slug)
            out.add(slug.split("-")[-1])
    return out


def looks_like_handle(term: str, names: AbstractSet[str] = frozenset()) -> bool:
    """True for a term that names a person, an account or a code rather than a
    subject: no vowel (``pmm``), any digit (``cr3119``, ``v2``), a short all-caps
    code (``SDO``), or a known bot or person name. The vowel test is an English
    one, so only a word :func:`_held_to_vowels` picks is held to it; a word with
    no letter at all (an emoji, a run of punctuation) still has no vowel."""
    for word in re.split(r"[\s_.-]+", term):
        if not word:
            continue
        low = word.lower()
        if low in names or _DIGIT.search(word):
            return True
        if _held_to_vowels(word) and not _VOWEL.search(word):
            return True
        if word.isupper() and len(word) <= 4:
            return True
    return term.lower() in names


def text_terms(text: str) -> set[str]:
    """The two-word phrases of *text*, lower case: two words of 3+ letters, not
    stop words, side by side. A word is read whole (:func:`_title_words`:
    ``café``, never ``caf``; a soft hyphen, a joiner or a variation selector
    inside it is passed over), so ``check-runs``, ``per_page`` and ``reviewer's``
    split into their words and a possessive's "s" falls away. The stop words are
    English ones, so only a word in the Latin script makes a phrase, read in its
    plain letters (NFKC: a fullwidth ``ｆｏｒ`` is the stop word ``for``): a word
    of any other script is passed over as punctuation is, and one that mixes
    Latin letters with another script's parts the words on either side. Single
    words of free text are left to the tags, which name a subject far more often
    than a stray word does."""
    words: list[str] = []
    for word in _title_words(_UNSEEN.sub("", text or "")):
        if _is_latin(word):
            words.append(unicodedata.normalize("NFKC", word).lower())
        elif any(map(_is_latin_letter, _spelling(word))):
            words.append("")  # under the letter floor: no pair across it
    keep = [
        w if sum(map(_is_letter, w)) >= 3 and w not in STOPWORDS and w not in DANGLING else None
        for w in words
    ]
    return {f"{a} {b}" for a, b in zip(keep, keep[1:]) if a and b and a != b and "'" not in a + b}


_SAYS = re.compile(
    r"\b([A-Z][a-z]{2,})(?:'s)?\s+(?:said|says|asked|asks|wants|wanted|decided|chose|closed|approved|"
    r"rejected|merged|noted|wrote|reported|confirmed|prefers|preferred|told|replied)\b"
)


def mentions(texts: Iterable[str]) -> set[str]:
    """People named in *texts*, lower case: ``@handles``, and a capitalised word
    right before a reporting verb ("Ray decided", "Bolin said")."""
    out: set[str] = set()
    for text in texts:
        out |= {m.lower().rstrip(".") for m in _MENTION.findall(text or "")}
        out |= {m.lower() for m in _SAYS.findall(text or "")}
    return out


def _is_letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L")


def _spells(ch: str) -> bool:
    """True for a letter that spells a word. A modifier letter (``ʻ``) only
    marks one, but another script's sign that stands in a word as a letter (the
    Arabic tatweel U+0640 or small waw U+06E5) spells it."""
    if unicodedata.category(ch) == "Lm":
        return not unicodedata.name(ch, "").startswith("MODIFIER LETTER ")
    return _is_letter(ch)


def _spelling(word: str) -> list[str]:
    """The letters that spell *word*, read as they show (NFKC: a decomposed ``č``
    is ``č``, a fullwidth ``ｐ`` is ``p``, ``º`` is ``o``)."""
    return [ch for ch in unicodedata.normalize("NFKC", word) if _spells(ch)]


def _is_latin_letter(ch: str) -> bool:
    return unicodedata.name(ch, "").startswith("LATIN ")


def _held_to_vowels(word: str) -> bool:
    """True for a word the English vowel test can judge: an ``@handle`` (with a
    fullwidth ``＠`` too), or a word whose spelling letters (:func:`_spelling`)
    are all in A-Z or mix A-Z with another script (``pmmй``). A word in one
    script with a letter outside A-Z (``für``, ``развертывание``, ``デプロイ``)
    is not held to it. The test itself reads the word as written, so a fullwidth
    ``ｐｍｍ`` is a handle as ``pmm`` is."""
    letters = _spelling(word)
    if unicodedata.normalize("NFKC", word).startswith("@") or all(ch.isascii() for ch in letters):
        return True
    return any(ch.isascii() for ch in letters) and not all(map(_is_latin_letter, letters))


def _is_latin(word: str) -> bool:
    """True for a word spelt in Latin letters only (``deploy``, ``Zürich``, and
    ``Oʻzbekiston``, whose ``ʻ`` is a modifier letter)."""
    if word.isascii():
        return True
    letters = _spelling(word)
    return bool(letters) and all(map(_is_latin_letter, letters))


def _has_words(clause: str) -> bool:
    """True for a clause long enough to title a memory: three letters of any
    script, or two of a spaceless one ("完了"). A bare "OK." is not."""
    letters = [ch for ch in clause if _is_letter(ch)]
    return len(letters) >= 3 or len(_SPACELESS_LETTER.findall("".join(letters))) >= 2


def _title_words(clause: str) -> list[str]:
    """The words of *clause* in any script: runs of letters with the marks
    that sit on them (a Devanagari vowel sign), a spaceless script's run kept
    apart from the letters beside it. A mark with no letter under it (the
    keycap marks of a keycap emoji) belongs to no word."""
    words: list[str] = []
    run, run_spaceless = "", False
    for ch in clause:
        if _is_letter(ch):
            spaceless = bool(_SPACELESS_LETTER.match(ch))
            if run and spaceless != run_spaceless:
                words.append(run)
                run = ""
            run, run_spaceless = run + ch, spaceless
        elif run and unicodedata.category(ch).startswith("M"):
            run += ch
        elif run:
            words.append(run)
            run = ""
    return words + [run] if run else words


def _carries_meaning(word: str, names: AbstractSet[str]) -> bool:
    """True for a title word that is no stop word, handle, id or name. The
    stop words and handle shapes are English ones, so a word in another script
    only needs two letters, and a spaceless script's run one."""
    if not word.isascii():
        return len(word) >= 2 or bool(_SPACELESS_LETTER.match(word))
    low = word.lower()
    return (
        low not in STOPWORDS
        and low not in DANGLING
        and len(word) >= 3
        and not looks_like_handle(word, names)
    )


def _cut(word: str) -> str:
    """*word* cut to :data:`TITLE_CHARS` when it is a spaceless script's run,
    which can hold a whole sentence; a mark stays with the letter it sits on."""
    if not _SPACELESS_LETTER.match(word) or len(word) <= TITLE_CHARS:
        return word
    end = TITLE_CHARS
    while end < len(word) and unicodedata.category(word[end]).startswith("M"):
        end += 1
    return word[:end]


def _one_gap(gap: re.Match[str]) -> str:
    """A run of whitespace as one line break when it holds one, else as one space."""
    return "\n" if "\n" in gap.group() else " "


def memory_title(text: str, names: AbstractSet[str] = frozenset()) -> str:
    """A short title from a memory's text: the first :data:`TITLE_WORDS` words
    of its first clause that carry meaning (no stop words, handles, ids or
    names), in any script, a leading date or time skipped. A first clause too
    short to title it (:func:`_has_words`) gives way to the next."""
    flat = re.sub(r"\s+", _one_gap, text or "").strip()
    body = _LEADING_STAMP.sub("", flat) or flat
    clause = next((p.strip() for p in _CLAUSE.split(body) if _has_words(p)), body)
    words = [_cut(w) for w in _title_words(clause) if _carries_meaning(w, names)]
    title = clean_term(" ".join(words[:TITLE_WORDS])) or ""
    # One past-tense verb ("Opened") names an act, not a subject.
    return "" if " " not in title and title.lower().endswith("ed") else title


#: Rows between two calls of :func:`cluster_terms`' *on_rows*.
ROWS_TOLD = 500


def cluster_terms(
    members: Mapping[int, Sequence[str]],
    tokens: Mapping[str, Sequence[str]],
    texts: Mapping[str, str],
    names: AbstractSet[str],
    usable_token: Callable[[str], bool],
    on_rows: Callable[[int], None] = lambda _n: None,
) -> tuple[dict[int, list[tuple[str, float]]], dict[str, dict[str, float]]]:
    """Each cluster's terms best first, with their scores: c-TF-IDF over the
    rows' tags/namespaces (where *usable_token* allows them) and text terms,
    each trimmed of dangling words (:func:`clean_term`). Also each row's terms,
    for :func:`name_terms` to check which terms share memories. *on_rows* hears
    how many rows' terms are read, every :data:`ROWS_TOLD` rows."""
    row_terms: dict[str, dict[str, float]] = {}
    for rows in members.values():
        for rid in rows:
            if len(row_terms) % ROWS_TOLD == 0:
                on_rows(len(row_terms))
            terms: dict[str, float] = {}
            for t in tokens.get(rid, ()):
                if usable_token(t):
                    clean = clean_term(
                        t.replace("_", " ").replace("-", " ").replace(".", " ").strip()
                    )
                    if clean:
                        terms[clean] = TAG_WEIGHT
            for t in text_terms(texts.get(rid, "")):
                clean = clean_term(t)
                if clean and " " in clean:
                    terms.setdefault(clean, PHRASE_WEIGHT)
            row_terms[rid] = terms
    df_all: dict[str, int] = defaultdict(int)
    for terms in row_terms.values():
        for t in terms:
            df_all[t] += 1
    avg = sum(len(r) for r in members.values()) / max(1, len(members))
    out: dict[int, list[tuple[str, float]]] = {}
    for cid, rows in members.items():
        if not rows:
            continue
        df: dict[str, int] = defaultdict(int)
        weight: dict[str, float] = {}
        for rid in rows:
            for t, w in row_terms.get(rid, {}).items():
                df[t] += 1
                weight[t] = max(weight.get(t, 0.0), w)
        floor = max(2, math.ceil(MIN_SHARE * len(rows))) if len(rows) > 2 else 1
        scored = []
        for t, n in df.items():
            if n < floor or (weight[t] == PHRASE_WEIGHT and n < PHRASE_SHARE * len(rows)):
                continue
            # An id (a hash, a ticket or PR number) never names a topic.
            if _DIGIT.search(t):
                continue
            score = (n / len(rows)) * math.log(1 + avg / df_all[t]) * weight[t]
            if looks_like_handle(t, names):
                score *= HANDLE_WEIGHT
            scored.append((t, score))
        scored.sort(key=lambda ts: (-ts[1], ts[0]))
        out[cid] = scored
    return out, row_terms


def name_terms(
    scored: Sequence[tuple[str, float]],
    rows: Sequence[str],
    row_terms: Mapping[str, Mapping[str, float]],
) -> list[str]:
    """The terms a topic's name is made of: the best one, and the next best that
    shares no word with it only when the two are carried by the same memories
    (:data:`CO_SHARE` of the rows that carry the rarer one)."""
    picked = pick_terms(scored)
    if len(picked) < 2:
        return picked
    a, b = picked
    with_a = sum(1 for r in rows if a in row_terms.get(r, {}))
    with_b = sum(1 for r in rows if b in row_terms.get(r, {}))
    both = sum(1 for r in rows if a in row_terms.get(r, {}) and b in row_terms.get(r, {}))
    return picked if both >= CO_SHARE * max(1, min(with_a, with_b)) else [a]


def pick_terms(scored: Sequence[tuple[str, float]], count: int = 2) -> list[str]:
    """The best *count* terms that share no word: a phrase and a word inside it
    (``pr review``, ``review``) are one."""
    picked: list[str] = []
    seen: set[str] = set()
    for t, _ in scored:
        words = {w.rstrip("s") for w in t.split()}
        if words & seen:
            continue
        seen |= words
        picked.append(t)
        if len(picked) == count:
            break
    return picked


def is_weak(scored: Sequence[tuple[str, float]]) -> bool:
    """True when even the best term scores under :data:`WEAK_SCORE`."""
    return not scored or scored[0][1] < WEAK_SCORE
