"""The words of an ask, and how well each one matches a session's text, in any script.

``sessions_find`` compares the words the person remembers with a title, a folder, a tag
and a summary. A script written with spaces gives its words itself. The others are read
as the session search reads them, never by a splitter of this module's own: the text is
folded by ``search_fold.fold_text``, cut into scripts by ``cjk_script.script_runs``, and a
run of Han characters is split by the gateway's dictionary
(``history_search._cjk_words``). Where no dictionary answers (kana, Thai, a host
without it) a run is compared by its overlapping character pairs, the evidence that
search ranks such a run by.

A word of an unspaced script is looked for INSIDE the text, since the text has no word
borders to compare with. One shared character is never a match for a longer word.

One function, :func:`_runs`, splits the ask and every text it is compared with. A letter
keeps its combining marks and joiners there, so a script that needs them (Devanagari,
Bengali, Tamil, Arabic, Khmer) gives whole words on both sides.

How well the words match only ranks a session. Whether it is THE one the person asked for is
one rule of its own, :func:`is_whole`: its title has the words as they were asked, whole and
in their order. ``test_desktop_agent_sessions_rules.py`` is its table.
"""

from __future__ import annotations

import difflib
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from kiro_crew.cjk_script import is_cjk_char, is_kana_char, script_runs
from kiro_crew.search_fold import fold_clusters, fold_text, is_mark

_EXACT: Final = 1.0
_STEM: Final = 0.9
_PREFIX: Final = 0.8
_NEAR: Final = 0.6
_NEAR_RATIO: Final = 0.8
_PREFIX_MIN_CHARS: Final = 3
#: What a text must hold of a long unspaced word's pieces: this part, and two of them, so
#: ``로그`` (a log) is no match for ``로그인`` (a sign-in).
_PIECES_MIN: Final = 0.5
_PIECES_MIN_COUNT: Final = 2
#: A lone character of a longer ask is weak evidence, as in the session search.
LIGHT_WEIGHT: Final = 0.25

_SUFFIXES: Final = ("ing", "ed", "s")
_STEM_MIN_CHARS: Final = 3

LATIN: Final = "latin"  # any script with word spaces, Hangul aside
HAN: Final = "han"  # Chinese and Japanese
HANGUL: Final = "hangul"
EXACT: Final = "exact"  # with a digit or a sign in it: only as written
THAI: Final = "thai"  # Thai, Lao, Burmese, Khmer: no spaces, marks inside words
#: How many characters one piece of a run has, by script.
_PIECE_CHARS: Final = {HAN: 2, HANGUL: 2, THAI: 3}

#: The signs before a term that a text may write another way (``#42``).
_LEAD_SIGNS: Final = "#$@=+-\u2212"
#: A term whose parts are all shorter than this is no words joined by signs (``R&D``).
_JOINED_PART_CHARS: Final = 3

#: Words an ask about a session carries that name no session.
_STOP_WORDS: Final = frozenset(
    {
        "a", "about", "an", "and", "any", "at", "can", "chat", "did", "doing",
        "find", "for", "from", "go", "i", "in", "is", "it", "me", "my", "of",
        "on", "one", "open", "or", "remember", "session", "sessions", "show",
        "take", "that", "the", "this", "to", "was", "were", "where", "which",
        "with", "working",
        # Chinese, simplified and traditional.
        "的", "了", "在", "是", "我", "我的", "把", "给", "給", "去", "到", "带", "帶", "和",
        "跟", "与", "與", "吗", "嗎", "呢", "吧", "里", "裡", "请", "請", "帮", "幫", "帮我",
        "幫我", "那", "那个", "那個", "这", "這", "这个", "這個", "哪个", "哪個", "一个", "一個",
        "找", "找到", "带我去", "帶我去", "打开", "打開", "关于", "關於", "有关", "有關", "正在", "会话", "會話",
        "聊天", "对话", "對話",
        # Japanese.
        "あの", "その", "この", "どの", "セッション", "チャット", "会話", "していた", "している",
        "してた", "してる", "について", "に関する", "開いて", "見せて", "探して", "ください",
        # Korean, without its particles.
        "그", "저", "이", "내", "나의", "세션", "채팅", "대화", "있는", "있던", "하는", "하던",
        "했던", "찾아", "찾아줘", "열어", "열어줘", "보여줘", "관한", "대한", "관련",
        # Thai.
        "เซสชัน", "แชท", "ที่", "นั้น", "นี้", "กำลัง", "เกี่ยวกับ", "ของฉัน",
    }
)  # fmt: skip
#: The ones cut out of a run no dictionary split, longest first.
_STOP_PHRASES: Final = tuple(
    sorted((w for w in _STOP_WORDS if len(w) > 1 and not w.isascii()), key=len, reverse=True)
)
#: The single characters among them, cut from the ends of such a run.
_STOP_CHARS: Final = "".join(w for w in _STOP_WORDS if len(w) == 1 and not w.isascii())
#: What a Japanese word is followed by, and a Korean one carries at its end.
_KANA_PARTICLES: Final = "をのはがにでともへ"
_HANGUL_PARTICLES: Final = (
    "으로", "에서", "에게", "까지", "부터", "을", "를", "이", "가", "은", "는", "의", "에",
    "로", "와", "과", "도", "만",
)  # fmt: skip
_HANGUL_STEM_MIN_CHARS: Final = 2


@dataclass(frozen=True)
class Word:
    """One word of an ask, folded."""

    text: str
    script: str = LATIN
    #: A lone character, or a run of hiragana only: it adds a little.
    light: bool = False


@dataclass(frozen=True)
class Match:
    """How well a text holds an ask's words: 0 to their number, the parts of the text
    that matched (as written, in its order)."""

    value: float = 0.0
    shown: tuple[str, ...] = ()


def stem(word: str) -> str:
    """*word* less one common English ending, kept at :data:`_STEM_MIN_CHARS` or more."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= _STEM_MIN_CHARS:
            return word[: -len(suffix)]
    return word


def _bare_hangul(word: str) -> str:
    """*word* less one Korean particle, kept at two syllables or more."""
    for particle in _HANGUL_PARTICLES:
        if word.endswith(particle) and len(word) - len(particle) >= _HANGUL_STEM_MIN_CHARS:
            return word[: -len(particle)]
    return word


# ── the scripts of a text ──


def _is_hiragana(ch: str) -> bool:
    return "ぁ" <= ch <= "ゟ"


def _han(_ch: str) -> str:
    return HAN


def _script_of(ch: str) -> str:
    """The script of *ch* outside the CJK set."""
    cp = ord(ch)
    if 0xAC00 <= cp <= 0xD7A3:
        return HANGUL
    if 0x0E00 <= cp <= 0x0EFF or 0x1000 <= cp <= 0x109F or 0x1780 <= cp <= 0x17FF:
        return THAI
    return LATIN


def _in_word(ch: str) -> bool:
    return ch.isalnum() or is_mark(ch)


def _letters(word: str) -> int:
    """How many letters *word* has, its marks and joiners aside."""
    return sum(not is_mark(ch) for ch in word)


def _runs(folded: str) -> Iterator[tuple[int, str, str]]:
    """``(start, run, script)`` of each letter-and-digit run of *folded*, one script each."""
    at = 0
    for is_word, group in groupby(folded, key=_in_word):
        text = "".join(group)
        if is_word:
            start = at
            # The iteration mark stands for the Han character before it.
            for chunk, is_cjk in script_runs(text.replace("々", "一")):
                for script, same in groupby(chunk, key=_han if is_cjk else _script_of):
                    size = len(list(same))
                    run = text[start - at : start - at + size]
                    # A mark with no letter of this run before it is an emoji's.
                    lead = next((i for i, ch in enumerate(run) if not is_mark(ch)), size)
                    if lead < size:
                        yield start + lead, run[lead:], script
                    start += size
        at += len(text)


# ── the words of an ask ──


def ask_words(query: str) -> list[Word]:
    """BLOCKING on the first Chinese ask (it loads the dictionary). The words of *query*
    that can name a session, in order, without repeats. Words that only frame an ask are all
    it has when they are the name itself (``Go``), and are kept then."""
    words: dict[str, Word] = {}
    terms = dict(_terms(fold_text(query)))
    for term, script in terms.items():
        for word in _words_of(term, script):
            if word.text not in _STOP_WORDS:
                words.setdefault(word.text, word)
    return list(words.values()) or [
        Word(term, script, light=_letters(term) == 1) for term, script in terms.items()
    ]


#: What a word of an ask is read without, at its ends.
_TOKEN_ENDS: Final = ".,;:!?…。，、；：！？\"'`“”‘’«»「」『』()[]{}（）【】《》〈〉"


def _terms(folded: str) -> Iterator[tuple[str, str]]:
    """The runs of *folded*; a token with a digit, or one that signs join from short parts
    (``R&D``), is one term as it is written."""
    for part in folded.split():
        token = part.strip(_TOKEN_ENDS)
        runs = [(run, script) for _start, run, script in _runs(token)]
        short = all(_letters(run) < _JOINED_PART_CHARS for run, _script in runs)
        signed = len(runs) > 1 or (bool(runs) and runs[0][0] != token)
        if {script for _run, script in runs} == {LATIN} and (
            _has_digit(token) or (signed and short)
        ):
            yield token.lstrip(_LEAD_SIGNS), EXACT
        else:
            yield from runs


def _words_of(run: str, script: str) -> Iterable[Word]:
    if script == EXACT:
        return [Word(run, EXACT)]
    if script == LATIN:
        return [Word(run, light=_letters(run) == 1)]
    if script == HANGUL:
        bare = _bare_hangul(run)
        return [] if bare in _STOP_WORDS else [Word(run, HANGUL)]
    if script == THAI:
        return [Word(piece, THAI) for piece in _without_phrases(run)]
    return [_han_word(piece) for piece in _han_pieces(run)]


def _han_word(piece: str) -> Word:
    return Word(piece, HAN, light=len(piece) == 1 or all(map(_is_hiragana, piece)))


def _without_phrases(run: str) -> list[str]:
    for phrase in _STOP_PHRASES:
        run = run.replace(phrase, " ")
    return run.split()


def _han_pieces(run: str) -> Iterator[str]:
    """The dictionary's words of a Han run, or what stands between the framing words of a
    run it does not split."""
    if any(map(is_kana_char, run)):
        for piece in _without_phrases(run):
            yield from _kana_pieces(piece)
        return
    from kiro_crew.history_search import CJK_SEGMENT_MAX_RUN_CHARS, _cjk_words

    size = CJK_SEGMENT_MAX_RUN_CHARS
    parts = [run[i : i + size] for i in range(0, len(run), size)]
    split = _cjk_words(parts)
    for part in parts:
        if part not in split:
            yield from filter(None, (p.strip(_STOP_CHARS) for p in _without_phrases(part)))
            continue
        # Neighbouring single characters are a word the dictionary lacks.
        for alone, same in groupby(split[part], key=lambda w: len(w) == 1 and w not in _STOP_WORDS):
            yield from _without_phrases("".join(same)) if alone else same


def _kana_pieces(piece: str) -> Iterator[str]:
    """A Japanese run cut where hiragana ends, each part less the particle it ends in."""
    start = 0
    for at in range(1, len(piece) + 1):
        if at == len(piece) or (_is_hiragana(piece[at - 1]) and not _is_hiragana(piece[at])):
            part = piece[start:at]
            start = at
            yield part.rstrip(_KANA_PARTICLES) or part


# ── is it the one? ──


def is_whole(ask: str, title: str) -> bool:
    """Whether the words of *ask*, as white space parts them, stand in *title* side by side
    and in order, each equal to the one there. The same for every script. An open without a
    question rests on this, so all that it does not see is only nearest."""
    asked, held = fold_text(ask).split(), fold_text(title).split()
    size = len(asked)
    return size > 0 and any(held[at : at + size] == asked for at in range(len(held) - size + 1))


# ── the match ──


#: The answer for each pair of words one find has compared: sessions share most of theirs.
Seen = dict[tuple[str, str], float]


def match_text(words: list[Word], text: str, seen: Seen | None = None) -> Match:
    """How well *text* holds *words*. *seen* is kept between the texts of one find."""
    seen = {} if seen is None else seen
    folded = fold_text(text)
    spaced = [(start, run) for start, run, script in _runs(folded) if script == LATIN]
    total = 0.0
    spans: dict[str, tuple[int, int]] = {}
    for word in words:
        value, start, end = (
            _spaced_match(word.text, spaced, seen)
            if word.script == LATIN
            else (
                _exact_match(word, folded) if word.script == EXACT else _inside_match(word, folded)
            )
        )
        if value:
            total += value * (LIGHT_WEIGHT if word.light else 1.0)
            spans.setdefault(folded[start:end], (start, end))
    shown = _as_written(text, sorted(spans.values()))
    return Match(total, shown)


def _as_written(text: str, spans: list[tuple[int, int]]) -> tuple[str, ...]:
    """The parts of *text* at *spans* of its fold, which can move every position."""
    if text.isascii() or not spans:
        return tuple(text[start:end] for start, end in spans)
    _folded, source, folded = fold_clusters(text)
    source.append(len(text))
    return tuple(
        text[source[bisect_right(folded, start) - 1] : source[bisect_left(folded, end)]]
        for start, end in spans
    )


def _has_digit(word: str) -> bool:
    return any(ch.isdigit() for ch in word)


def _spaced_match(token: str, runs: list[tuple[int, str]], seen: Seen) -> tuple[float, int, int]:
    best, at, size = 0.0, 0, 0
    for start, run in runs:
        value = seen.get((token, run))
        if value is None:
            value = seen[(token, run)] = _word_match(token, run)
        if value > best:
            best, at, size = value, start, len(run)
    return best, at, at + size


def _word_match(token: str, word: str) -> float:
    if word == token:
        return _EXACT
    if stem(word) == stem(token):
        return _STEM
    if _letters(token) >= _PREFIX_MIN_CHARS and word.startswith(token):
        return _PREFIX
    return _NEAR if _is_near(token, word) else 0.0


def _is_near(token: str, word: str) -> bool:
    """Whether two words of four letters or more are spelled nearly alike. The full
    comparison is slow, so the lengths and then the letters rule out most pairs first. A
    word that only has *token* inside it is another word (``port``, ``report``)."""
    if token in word:
        return False
    short, both = min(len(token), len(word)), len(token) + len(word)
    if short < 4 or 2 * short < _NEAR_RATIO * both:
        return False
    matcher = difflib.SequenceMatcher(None, token, word)
    return matcher.quick_ratio() >= _NEAR_RATIO and matcher.ratio() >= _NEAR_RATIO


def _exact_match(word: Word, text: str) -> tuple[float, int, int]:
    """*word* where folded *text* has it as written, with no letter or digit running on."""
    term = word.text
    at = text.find(term)
    while at >= 0:
        end = at + len(term)
        before = at > 0 and _is_spaced_letter(text[at - 1])
        after = term[-1].isalnum() and end < len(text) and _is_spaced_letter(text[end])
        if not before and not after:
            return _EXACT, at, end
        at = text.find(term, at + 1)
    return 0.0, 0, 0


def _is_spaced_letter(ch: str) -> bool:
    """Whether *ch* is a letter or digit of a script with word spaces."""
    return ch.isalnum() and ch != "々" and not is_cjk_char(ch) and _script_of(ch) == LATIN


def _inside_match(word: Word, text: str) -> tuple[float, int, int]:
    """``(value, start, end)`` of *word* inside *text*, whole or by its pieces."""
    token = _bare_hangul(word.text) if word.script == HANGUL else word.text
    at = text.find(token)
    if at >= 0:
        value = _EXACT if word.script != HANGUL else _hangul_value(token, text)
        return value, at, at + len(token)
    size = _PIECE_CHARS[word.script]
    pieces = {token[i : i + size] for i in range(len(token) - size + 1)}
    count = sum(piece in text for piece in pieces)
    if count < _PIECES_MIN_COUNT or count < _PIECES_MIN * len(pieces):
        return 0.0, 0, 0
    longest = difflib.SequenceMatcher(None, text, token, autojunk=False).find_longest_match()
    return _STEM * count / len(pieces), longest.a, longest.a + longest.size


def _hangul_value(token: str, text: str) -> float:
    """Korean has word spaces: the word itself counts for more than a part of a longer one."""
    words = [run for _start, run, script in _runs(text) if script == HANGUL]
    if any(_bare_hangul(run) == token or run == token for run in words):
        return _EXACT
    return _STEM if any(run.startswith(token) for run in words) else _PREFIX


# ── what the chats are searched for ──

#: A run no dictionary split may hold more than the word a chat has, so its two ends of
#: this many characters are searched too, and while nothing matched, up to
#: :data:`_INNER_PARTS` parts between them.
_END_CHARS: Final = {HAN: 4, THAI: 8}
_INNER_PARTS: Final = 6


@dataclass(frozen=True)
class Search:
    """One query for the chats."""

    query: str
    #: Worth asking for while something else matched already.
    telling: bool = True
    #: The word of the ask it is, or is a part of.
    word: str = ""


def _search_text(word: Word) -> str:
    """*word* as the session search is asked for it: less an ending a chat may not have."""
    if word.script == HANGUL:
        return _bare_hangul(word.text)
    return stem(word.text) if word.script == LATIN else word.text


def _parts(text: str, size: int) -> Iterator[tuple[str, bool]]:
    """*text*, its two ends of *size* characters, and what stands between those; and
    whether each is telling."""
    yield from ((part, True) for part in (text, text[-size:], text[:size]))
    step = max(1, size // 2)
    inner = range(step, len(text) - size, step)
    yield from ((text[at : at + size], False) for at in inner[:_INNER_PARTS])


def searches(words: list[Word]) -> tuple[Search | None, list[Search]]:
    """The one query for every word that matters, and the queries to ask one at a time, the
    most telling first. A lone character is in neither: every chat holds it."""
    named = [w for w in words if _letters(w.text) > 1]
    ask = [w for w in named if not w.light] or named
    if not ask:
        return None, []
    out: dict[str, tuple[int, Search]] = {}
    for word in named:
        text = _search_text(word)
        if word.script == EXACT:
            out.setdefault(text, (2 * len(text), Search(text, telling=True, word=text)))
            continue
        for part, telling in _parts(text, _END_CHARS.get(word.script, len(text))):
            # A character of an unspaced script says about as much as two letters.
            size = len(part) * (1 if word.script == LATIN else 2)
            telling = telling and size >= 4 and not word.light
            out.setdefault(part, (size, Search(part, telling=telling, word=text)))
    alone = sorted(out.values(), key=lambda item: (not item[1].telling, -item[0]))
    every = Search(" ".join(map(_search_text, ask)))
    return every, [search for _size, search in alone]


__all__ = [
    "Match",
    "Search",
    "Seen",
    "Word",
    "ask_words",
    "is_whole",
    "match_text",
    "searches",
    "stem",
]
