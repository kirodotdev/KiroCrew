"""A request and a stored lesson that hold combining marks share their whole words.

``\\w`` does not match a combining mark, so the ``\\w+`` words of a Hindi, Bengali or Tamil
text are runs of bare consonants. The vector store's lesson read paths add
``lesson_validation.cjk_parts`` to those words: the session-start findings tier, the
activity block and the per-message lessons. These tests pin that ``cjk_parts`` gives a
word that holds a mark whole, and that the three paths then match a request to a lesson
written in the same script. Every text is made up.
"""

from __future__ import annotations

import random
import re
import unicodedata

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import memory_stores
from kiro_crew.lesson_validation import cjk_parts, split_cjk_word
from kiro_crew.memory import MemoryStore
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

# name: (lesson, on-topic request, off-topic request)
CASES = {
    "hindi": (
        "डेटाबेस माइग्रेशन से पहले बैकअप सत्यापित करें",
        "डेटाबेस माइग्रेशन कैसे चलाएं?",
        "आज दोपहर का मौसम कैसा रहेगा",
    ),
    "bengali": (
        "ডাটাবেস মাইগ্রেশনের আগে ব্যাকআপ যাচাই করুন",
        "ডাটাবেস ব্যাকআপ কীভাবে নেব?",
        "আজ বিকেলে আবহাওয়া কেমন থাকবে",
    ),
    "tamil": (
        "தரவுத்தள இடமாற்றத்திற்கு முன் காப்புப்பிரதியை சரிபார்க்கவும்",
        "தரவுத்தள காப்புப்பிரதியை எப்படி எடுப்பது?",
        "இன்று மதியம் வானிலை எப்படி இருக்கும்",
    ),
    "accent": (
        unicodedata.normalize("NFD", "Vérifier la sauvegarde avant la migration des données"),
        unicodedata.normalize("NFD", "Comment vérifier la sauvegarde des données ?"),
        unicodedata.normalize("NFD", "Quel temps fera-t-il cet après-midi"),
    ),
    "english": (
        "Verify the backup before a database migration",
        "How do I run the database migration?",
        "What will the weather be this afternoon",
    ),
}
HINDI_LESSON, HINDI_ON, HINDI_OFF = CASES["hindi"]


@pytest.fixture(params=["default", "private"])
def store(request, tmp_path, monkeypatch):
    if request.param == "default":
        opened = VectorMemoryStore(db_path=tmp_path / "memory.db")
        opened.init()
    else:
        monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
        directory = declare_v2_store(tmp_path, "member-alice")
        opened = open_member_database(
            directory / "memory.db", member_id="alice", store_id="member-alice"
        )
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def vector_store(tmp_path):
    opened = VectorMemoryStore(db_path=tmp_path / "memory.db")
    opened.init()
    opened.embed_fn = None
    try:
        yield opened
    finally:
        opened.close()


def _findings(store, query: str) -> str:
    return store.get_lessons_context(
        query,
        background=True,
        hard_cap=99_000,
        directive_budget=2_000,
        experience_budget=2_000,
        relevance_rule="enforce",
    )


def _activity(store: MemoryStore, query: str) -> str:
    return store.get_activity_context(query=query, relevance_rule="enforce")


def test_a_hindi_request_gets_its_finding_under_the_relevance_rule(store):
    assert store.write_lesson(HINDI_LESSON, applies="on_topic")
    on_topic = _findings(store, HINDI_ON)
    assert HINDI_LESSON in on_topic
    assert "[Withheld all" not in on_topic
    assert "[Withheld all 1 past findings" in _findings(store, HINDI_OFF)


@pytest.mark.parametrize(
    "name",
    [
        "hindi",
        "bengali",
        "tamil",
        pytest.param("accent", id="accent-control"),
        pytest.param("english", id="english-control"),
    ],
)
def test_a_marked_message_gets_its_lesson_on_a_follow_up(vector_store, name):
    lesson, on_topic, off_topic = CASES[name]
    assert vector_store.write_lesson(lesson)
    assert vector_store.write_lesson("Keep commit messages short")

    def follow_up(message: str) -> list[tuple[str, str]]:
        return vector_store.turn_lessons(
            message, shown=lambda _text: False, max_rows=3, max_chars=2_000
        )

    assert [text for _, text in follow_up(on_topic)] == [lesson]
    assert follow_up(off_topic) == []


def test_a_hindi_activity_section_is_kept_for_its_request(tmp_path):
    activity = MemoryStore(workspace=tmp_path)
    activity.init()
    activity.write_projects(
        f"# Active Projects\n\n## One\n- {HINDI_LESSON}\n\n## Two\n- Keep commit messages short\n"
    )
    on_topic = _activity(activity, HINDI_ON)
    assert HINDI_LESSON in on_topic
    assert "Keep commit messages short" not in on_topic
    assert HINDI_LESSON not in _activity(activity, HINDI_OFF)


def _split_parts(text: str) -> set[str]:
    """The ``split_cjk_word`` pieces and pairs of each ``\\w+`` word of *text* that holds CJK."""
    parts: set[str] = set()
    for word in re.findall(r"\w+", text):
        pieces, pairs = split_cjk_word(word)
        if pieces != [word]:
            parts.update(pieces)
            parts |= pairs
    return parts


MIXED_WORD = "检查redis缓存"
_MIXED_PIECES, _MIXED_PAIRS = split_cjk_word(MIXED_WORD)


@pytest.mark.parametrize(
    "text,expected",
    [
        pytest.param("डेटाबेस माइग्रेशन", {"डेटाबेस", "माइग्रेशन"}, id="two-hindi-words"),
        pytest.param("ve\u0301rifier-vite", {"ve\u0301rifier"}, id="accent-beside-plain-word"),
        pytest.param("बैकअप_जांच", {"बैकअप_जांच"}, id="hindi-underscore-stays-one-word"),
        pytest.param("Verify the backup \u2014 then migrate", set(), id="separator-only"),
        pytest.param("Verify the backup before a migration", set(), id="ascii"),
        pytest.param(
            MIXED_WORD, set(_MIXED_PIECES) | set(_MIXED_PAIRS), id="chinese-and-latin-word"
        ),
    ],
)
def test_cjk_parts_gives_a_marked_word_whole(text, expected):
    assert cjk_parts(text) == expected


_PLAIN = (
    list("abcxyzABC019_")
    + [" ", " ", " ", "-", ".", "'", "\u2014", "\u00e9", "\u200b", "\u00a0"]
    + list("检查缓存磁盘")
    + list("설정변경")
)
_MARKS = ["\u0301", "\u093e", "\u093f", "\u094d", "\u0902", "\u09be", "\u09cd", "\u0bbe", "\u0bcd"]
_LETTERS = list("कखगडटबसমগযதரவ")


def _corpus(alphabet: list[str], seed: int) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 24))) for _ in range(2_000)]


def test_control_text_without_a_mark_gets_the_parts_of_the_plain_rule():
    """A text with no combining mark gets the same parts with or without the marked-word step.

    The corpus is built from characters that are not marks, so the expected set is the
    ``split_cjk_word`` pieces and pairs alone, and the test is green on a tree that has no
    marked-word step.
    """
    for text in _corpus(_PLAIN + _LETTERS, seed=1224):
        assert not any(unicodedata.category(ch).startswith("M") for ch in text)
        assert cjk_parts(text) == _split_parts(text), repr(text)


def _marked_runs(text: str) -> set[str]:
    """Maximal runs of letters, digits, underscores and marks holding a mark and a letter or digit."""
    found: set[str] = set()
    run, has_mark, has_letter = "", False, False
    for ch in text + " ":
        is_mark = unicodedata.category(ch).startswith("M")
        is_letter = ch.isalnum()
        if is_letter or ch == "_" or is_mark:
            run += ch
            has_mark, has_letter = has_mark or is_mark, has_letter or is_letter
        else:
            if has_mark and has_letter:
                found.add(run)
            run, has_mark, has_letter = "", False, False
    return found


def test_marked_text_keeps_the_plain_parts_and_adds_the_marked_words():
    corpus = _corpus(_PLAIN + _LETTERS + _MARKS + _MARKS, seed=1225)
    assert any(_marked_runs(text) for text in corpus)
    for text in corpus:
        plain = _split_parts(text)
        parts = cjk_parts(text)
        assert plain <= parts, repr(text)
        assert parts - plain == _marked_runs(text), repr(text)


def test_a_run_of_marks_alone_is_not_a_part():
    selectors = "\ufe0f" * 3
    assert cjk_parts("check \u2708\ufe0f mode") == set()
    assert cjk_parts(selectors) == set()
    assert cjk_parts("\u2708\ufe0f\u2708\ufe0f\u2708\ufe0f") == set()
    assert cjk_parts(f"mode {selectors} check") == set()
    assert cjk_parts("_\u093e_ \u0301\u0301\u0301") == set()


# Two unrelated texts that share two everyday words: "not" and "and" (a Bengali "not" is
# spelled with three code points: na, ya, nukta).
BENGALI_NOT = "\u09a8\u09af\u09bc"
PAIRS = {
    "hindi": ("कागि नहीं और जूझे", "तीमे नहीं और बाभो"),
    "hindi-three-code-point-pair": ("कागि नहीं लेकिन जूझे", "तीमे नहीं लेकिन बाभो"),
    "bengali": (f"কাগি এবং {BENGALI_NOT} জুঝে", f"তীমে এবং {BENGALI_NOT} ভোদা"),
    "tamil": ("காகி மற்றும் இல்லை சூசெ", "தீபே மற்றும் இல்லை ரூவோ"),
    "chinese": ("检查磁盘不是配置而且数据库", "今天下午不是出发而且旅行"),
    "korean": ("가나다 아니 마바사 그리고", "카타파 아니 그리고 거너더"),
    "english": ("bacodu not jaki and", "lamepi not and wuzo"),
}
#: (findings, activity, per-message) answers for each pair.
EVERYDAY = {
    "hindi": (True, True, False),
    "hindi-three-code-point-pair": (True, True, True),
    "bengali": (True, True, True),
    "tamil": (True, True, True),
    "chinese": (True, True, True),
    "korean": (True, True, True),
    "english": (True, True, False),
}


@pytest.mark.parametrize(
    "script",
    [
        "hindi",
        "hindi-three-code-point-pair",
        "bengali",
        "tamil",
        pytest.param("chinese", id="chinese-control"),
        pytest.param("korean", id="korean-control"),
        pytest.param("english", id="english-control"),
    ],
)
def test_an_everyday_marked_word_matches_as_an_everyday_word_of_a_script_without_a_stop_list_does(
    tmp_path, script
):
    """A pair sharing two everyday words is asked through the three read paths.

    The per-message path admits a lesson only when it shares at least two distinct stems
    (``_TURN_LESSON_TERMS`` = 2 in ``vector_memory_runtime/lessons.py``), so one shared
    word matches on no script and each pair here shares two. Findings and activity match
    on every script, as they do for English. The per-message cell of a marked script is
    the one of Chinese and Korean, which have no stop list; English has one and answers
    False. The Hindi cell with the word for "and" is False because that word has two
    code points and ``lesson_keywords`` keeps words longer than two, so the pair shares
    one stem; the pair with a longer second word answers True. The Chinese, Korean and English cells are the same
    on a tree without the marked-word step.
    """
    lesson, request = PAIRS[script]
    findings_store = VectorMemoryStore(db_path=tmp_path / "findings.db")
    findings_store.init()
    findings_store.embed_fn = None
    turn_store = VectorMemoryStore(db_path=tmp_path / "turn.db")
    turn_store.init()
    turn_store.embed_fn = None
    try:
        assert findings_store.write_lesson(lesson, applies="on_topic")
        assert turn_store.write_lesson(lesson)
        found = lesson in _findings(findings_store, request)
        follow_up = bool(
            turn_store.turn_lessons(request, shown=lambda _t: False, max_rows=3, max_chars=2_000)
        )
    finally:
        findings_store.close()
        turn_store.close()
    activity = MemoryStore(workspace=tmp_path / "activity")
    activity.init()
    activity.write_projects(f"# Active Projects\n\n## One\n- {lesson}\n")
    kept = lesson in _activity(activity, request)
    assert (found, kept, follow_up) == EVERYDAY[script]
