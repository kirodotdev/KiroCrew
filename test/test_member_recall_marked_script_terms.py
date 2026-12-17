"""Keyword recall reads an Indic word written with vowel signs or a virama as one word.

``\\w`` does not match those marks, so the alphanumeric split cut such a word into bare
consonants; ``memory_v2.terms`` keeps it whole for V2's scans and the session-start gate.
"""

from __future__ import annotations

import functools
from unittest import mock

import pytest
from member_memory_helpers import declare_v2_store
from test_semantic_value_escape_scoring import _indexed

from kiro_crew import (
    memory_lesson_topic_index,
    memory_recall,
    memory_stores,
    memory_v2,
    skill_search_index,
)
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_index import recall_rows, store_index
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database


@pytest.fixture
def member_store(tmp_path, monkeypatch):
    root = tmp_path / "memory_stores"
    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: root)
    directory = declare_v2_store(tmp_path, "member-asha")
    store = open_member_database(
        directory / "memory.db", member_id="asha", store_id="member-asha", embedding_dim=2
    )
    try:
        yield store
    finally:
        store.close()


@pytest.fixture
def default_store(tmp_path):
    store = VectorMemoryStore(db_path=tmp_path / "default" / "memory.db")
    store.init()
    try:
        yield store
    finally:
        store.close()


#: Twenty facts a Hindi-speaking owner keeps, and six questions with the facts that
#: answer each.
_HINDI_FACTS = {
    "project.staging": "स्टेजिंग डेटाबेस रीसेट हर सोमवार को होता है",
    "project.backup": "प्रोजेक्ट का डेटाबेस बैकअप हर रात दो बजे चलता है",
    "project.travel": "सप्ताहांत यात्रा की योजना गोवा के लिए है",
    "pref.food": "मुझे सब्ज़ी बिरयानी पसंद है",
    "project.meeting": "सोमवार को टीम बैठक होती है",
    "project.build": "बिल्ड सर्वर पर जांच चलती है",
    "project.release": "रिलीज़ हर महीने के पहले शुक्रवार को होती है",
    "project.owner": "भुगतान सेवा की मालिक प्रिया है",
    "project.alerts": "अलर्ट ईमेल पर आते हैं",
    "project.repo": "कोड रिपॉज़िटरी गिटहब पर है",
    "project.tests": "यूनिट टेस्ट हर कमिट पर चलते हैं",
    "project.logs": "लॉग तीस दिन तक रखे जाते हैं",
    "project.cache": "कैश की अवधि दस मिनट है",
    "project.docs": "दस्तावेज़ विकी में लिखे जाते हैं",
    "project.oncall": "ऑन कॉल रोटेशन साप्ताहिक है",
    "pref.language": "जवाब हिंदी में देना",
    "project.budget": "क्लाउड बजट हर तिमाही समीक्षा होती है",
    "project.vpn": "वीपीएन के बिना सर्वर तक पहुंच नहीं है",
    "project.design": "डिज़ाइन समीक्षा गुरुवार को होती है",
    "project.mobile": "मोबाइल ऐप का नया संस्करण जल्द आएगा",
}
_HINDI_QUESTIONS = {
    "डेटाबेस": {"project.staging", "project.backup"},  # "database"
    "डेटाबेस बैकअप": {"project.backup"},  # "database backup"
    "बैठक कब है": {"project.meeting"},  # "when is the meeting"
    "बिल्ड जांच": {"project.build"},  # "build check"
    "कैश की अवधि": {"project.cache"},  # "cache lifetime"
    "रिलीज़ कब होती है": {"project.release"},  # "when is the release"
}


def _facts_shown(store, read) -> dict[str, set[str]]:
    """Store every Hindi fact; the task facts each question's context shows (not ``pref.*``)."""
    for key, value in _HINDI_FACTS.items():
        assert store.set_semantic(key, value, 1.0, "user_explicit") is None
    shown = {}
    for question in _HINDI_QUESTIONS:
        context = read(question)
        shown[question] = {
            key
            for key, value in _HINDI_FACTS.items()
            if value in context and not key.startswith("pref.")
        }
    return shown


@pytest.mark.parametrize(
    "query,word",
    [
        ("डेटाबेस बैकअप", "डेटाबेस"),  # Hindi: "database backup"
        ("ডেটাবেস ব্যাকআপ", "ডেটাবেস"),  # Bengali
        ("தரவுத்தள காப்பு", "தரவுத்தள"),  # Tamil
        ("డేటాబేస్ బ్యాకప్", "డేటాబేస్"),  # Telugu
        ("ડેટાબેઝ", "ડેટાબેઝ"),  # Gujarati
        ("ಡೇಟಾಬೇಸ್", "ಡೇಟಾಬೇಸ್"),  # Kannada
        ("ഡാറ്റാബേസ്", "ഡാറ്റാബേസ്"),  # Malayalam
        ("ශ්\u200dරී ලංකාව", "ශ්රී"),  # Sinhala, its conjunct written with a joiner
    ],
)
def test_terms_keep_a_word_with_vowel_signs_whole(query, word):
    assert word in memory_v2.terms(query)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Ärger beim Deploy", {"ärger", "beim", "deploy"}),
        ("база данных", {"база", "данных"}),
        ("قاعدة البيانات", {"قاعدة", "البيانات"}),
        ("مُحَمَّد الْبَيَانَات", {"ال", "ان", "ات"}),  # Arabic with vowel marks
        ("ข้อมูลสำรอง", {"อม", "ลส", "ารอง"}),  # Thai, which does not space its words
        ("डेटा می\u200cروم می\u200cडेटा डेटा\u200cمی", {"डेटा", "می", "روم"}),  # Persian joiners
    ],
)
def test_terms_outside_the_indic_scripts_keep_the_alphanumeric_split(text, expected):
    assert memory_v2.terms(text) == expected


def test_terms_leave_out_a_short_indic_word_and_the_letters_of_a_whole_one():
    """``है`` ("is"), ``की`` ("of") and ``कब`` ("when") are two characters, as most
    postpositions, auxiliaries and question words are, so they are not terms; nor is
    ``कअप``, the run of letters ``\\w`` kept of ``बैकअप``, so one shared word is one match."""
    assert memory_v2.terms("रिलीज़ कब होती है") == {"रिलीज़", "होती"}
    assert memory_v2.terms("डेटाबेस बैकअप की अवधि ५") == {"डेटाबेस", "बैकअप", "अवधि", "५"}


@pytest.mark.parametrize(
    "query,text",
    [
        ("डेटाबेस", "प्रोजेक्ट का डेटाबेस बैकअप हर रात दो बजे चलता है।"),
        ("डेटाबेस रीसेट", "स्टेजिंग डेटाबेस रीसेट हर सोमवार को होता है।"),
        ("ডেটাবেস", "প্রকল্পের ডেটাবেস ব্যাকআপ প্রতি রাতে চলে।"),
    ],
)
def test_keyword_recall_finds_an_indic_episode_without_model(member_store, query, text):
    member_store.write_episodic(text, defer_embedding=True)
    target = next(r["id"] for r in member_store.get_episodic_list() if r["text"] == text)
    found = member_store.search_episodic(query_text=query, relevance_filter=True)
    assert [row["id"] for row in found] == [target]


def test_member_store_recall_finds_each_hindi_answer_and_no_other_fact(member_store):
    shown = _facts_shown(member_store, lambda q: member_store.recall(q)["semantic_context"])
    assert shown == _HINDI_QUESTIONS


@pytest.mark.parametrize(
    "question,main_text",
    [
        ("डेटाबेस बैकअप CI", "ci कअप"),
        ("\u0958\u0930\u094d\u095b", ""),  # "क़र्ज़" ("loan"), its nukta letters precomposed
        ("\u095e\u093e\u0907\u0932", "इल"),  # "फ़ाइल" ("file"), a vowel sign after its nukta letter
    ],
)
def test_member_store_recall_ranks_lessons_without_whole_indic_words(
    member_store, monkeypatch, question, main_text
):
    """The lesson ranking cuts its query again with ``\\w``, which leaves a whole Indic word
    as single letters to rank on, so recall hands it the terms and spellings main does."""
    spy = mock.Mock(wraps=member_store.get_lessons_context)
    monkeypatch.setattr(member_store, "get_lessons_context", spy)
    member_store.recall(question)
    assert spy.call_args.args[0] == main_text


def test_default_store_recall_keeps_the_alphanumeric_terms(default_store):
    """V1's fact scan cuts its query again with ``\\w`` and keeps one-letter pieces, so
    a whole marked word there would match nearly every fact. The default store gets
    the alphanumeric terms only: it finds what they find, and no unrelated fact."""
    shown = _facts_shown(default_store, lambda q: default_store.recall(q)["semantic_context"])
    assert shown == {
        "डेटाबेस": set(),
        "डेटाबेस बैकअप": {"project.backup"},
        "बैठक कब है": {"project.meeting"},
        "बिल्ड जांच": set(),
        "कैश की अवधि": {"project.cache"},
        "रिलीज़ कब होती है": set(),
    }


@pytest.mark.parametrize("kind", ["default", "member"])
def test_session_start_gate_admits_each_hindi_answer_and_no_other_fact(kind, request):
    """The session-start gate measures a fact on ``memory_v2.terms`` on either store."""
    store = request.getfixturevalue(f"{kind}_store")
    shown = _facts_shown(store, lambda q: store.get_semantic_context(q, relevance_rule="enforce"))
    assert shown == _HINDI_QUESTIONS


def test_an_index_cut_without_marked_words_is_rebuilt(member_store, monkeypatch):
    """The memory index saves the words ``memory_v2.terms`` cuts. A build cut without
    whole marked words records ``DOC_WORDS`` ``w2``, so it is not read as current:
    recall scans until the rebuild, and the rebuilt index names the Hindi fact."""
    value = "स्टेजिंग डेटाबेस रीसेट हर सोमवार को होता है"
    assert member_store.set_semantic("project.staging", value, 1.0, "user_explicit") is None
    split_only = functools.partial(memory_v2.terms, marked_words=False)
    with monkeypatch.context() as earlier:
        earlier.setattr(memory_v2, "terms", split_only)
        earlier.setattr(memory_v2, "_row_terms_cache", type(memory_v2._row_terms_cache)())
        earlier.setattr(memory_v2, "_row_terms_size", 0)
        earlier.setattr(store_index, "DOC_WORDS", "w2")
        index = _indexed(member_store)
    scheduled: list[bool] = []
    index._schedule_build = lambda: scheduled.append(True)  # type: ignore[method-assign]
    assert recall_rows.fact_candidates(member_store, "डेटाबेस", None).ids is None
    assert scheduled
    assert value in member_store.recall("डेटाबेस")["semantic_context"]
    index._building = True
    index._build()
    assert recall_rows.fact_candidates(member_store, "डेटाबेस", None).ids == {"project.staging"}


_FILE_PRECOMPOSED = "\u095e\u093e\u0907\u0932"  # "फ़ाइल" ("file"), its nukta letter precomposed
_FILE_DECOMPOSED = "\u092b\u093c\u093e\u0907\u0932"  # the same word, its nukta a mark


@pytest.mark.parametrize(
    "page,question",
    [
        (_FILE_PRECOMPOSED, _FILE_PRECOMPOSED),
        (_FILE_PRECOMPOSED, _FILE_DECOMPOSED),
        (_FILE_DECOMPOSED, _FILE_PRECOMPOSED),
    ],
)
def test_the_notebook_search_finds_a_nukta_word_whichever_form_it_is_typed_in(
    tmp_path, page, question
):
    """unicode61 cuts "फ़ाइल" ("file") at its vowel sign and reads its nukta letter
    precomposed as other tokens than with the nukta as a mark. The search matches the word
    whole against the page's own terms, which read both forms as one; not "मोबाइल", whose
    letters after the vowel sign are the same."""
    store = MemoryStore(workspace=tmp_path)
    store.write_projects(f"# Active Projects\n\n- साझा {page} ड्राइव पर है\n")
    store.write_preferences("# User Preferences\n\n- नया मोबाइल फोन\n")

    rows = store.search(question, match_any=True, strict=True)

    assert [page in row["snippet"] for row in rows] == [True]


def test_a_page_without_an_indic_character_is_not_cut_for_an_indic_term(monkeypatch):
    """No other character folds into an Indic one, so the notebook search answers such a
    page without cutting it into the row-terms cache member memory shares."""
    monkeypatch.setattr(memory_v2, "_row_terms_cache", type(memory_v2._row_terms_cache)())
    monkeypatch.setattr(memory_v2, "_row_terms_size", 0)

    assert not memory_v2.holds_term("the shared data is on the drive", "डेटा")
    assert not memory_v2._row_terms_cache
    assert memory_v2.holds_term("साझा डेटा ड्राइव पर है", "डेटा")
    assert len(memory_v2._row_terms_cache) == 1


@pytest.mark.parametrize(
    "word,page,other",
    [
        # "data" ("the shared data is on the drive"), and "send the details": its consonants
        ("डेटा", "साझा डेटा ड्राइव पर है", "डिटेल भेजो"),
        # "day" ("the day off is Friday"), and "help the poor": its letters, another vowel sign
        ("दिन", "छुट्टी का दिन शुक्रवार है", "दीन दुखी की मदद करो"),
        # "four" ("the meeting is at four"), and "read the news": a longer word that holds it
        ("चार", "चार बजे बैठक है", "समाचार पढ़ो"),
        # "night" ("the backup runs at night"), and "the Gujarat trip plan"
        ("रात", "रात को बैकअप चलता है", "गुजरात यात्रा की योजना"),
        # "123" ("the meeting is in room 123"), and "ticket 1234 is closed"
        ("१२३", "कमरा १२३ में बैठक", "टिकट १२३४ बंद है"),
    ],
)
def test_the_notebook_search_does_not_find_a_page_without_the_whole_word(
    tmp_path, word, page, other
):
    """unicode61 cuts an Indic word at each vowel sign, so the word's phrase there is its
    consonants alone, and they recur in other words; as text, the word recurs inside longer
    ones. The search matches it against each page's own terms, as member memory does."""
    store = MemoryStore(workspace=tmp_path)
    store.write_projects(f"# Active Projects\n\n- {page}\n")
    store.write_preferences(f"# User Preferences\n\n- {other}\n")

    rows = store.search(word, match_any=True, strict=True)

    assert [page in row["snippet"] for row in rows] == [True]


def test_a_notebook_snippet_opens_at_the_whole_word(tmp_path):
    """Not at a longer word holding its letters earlier on the page."""
    store = MemoryStore(workspace=tmp_path)
    # "the Gujarat trip plan", then "the backup runs at night" past a snippet's length
    lines = ["गुजरात यात्रा की योजना", *["release notes"] * 100, "रात को बैकअप चलता है"]
    store.write_projects("# Active Projects\n\n" + "".join(f"- {line}\n" for line in lines))

    [row] = store.search("रात", match_any=True, strict=True)

    assert "रात को बैकअप" in row["snippet"]


_LOAN_FORMS = (  # "क़र्ज़" ("loan"), each of its two nukta letters whole or in parts
    "\u0915\u093c\u0930\u094d\u091c\u093c",
    "\u0958\u0930\u094d\u091c\u093c",
    "\u0915\u093c\u0930\u094d\u095b",
    "\u0958\u0930\u094d\u095b",
)
_SISTER_FORMS = (  # "বোন" ("sister"), its vowel sign whole or in two parts
    "\u09ac\u09cb\u09a8",
    "\u09ac\u09c7\u09be\u09a8",
)
_CRORE_FORMS = (  # "ಕೋಟಿ" ("crore"), its vowel sign whole, in two parts or in three
    "\u0c95\u0ccb\u0c9f\u0cbf",
    "\u0c95\u0cca\u0cd5\u0c9f\u0cbf",
    "\u0c95\u0cc6\u0cc2\u0cd5\u0c9f\u0cbf",
)
_SRI_FORMS = (  # "Sri", with and without a zero-width joiner shaping its conjunct
    "\u0dc1\u0dca\u200d\u0dbb\u0dd3",
    "\u0dc1\u0dca\u0dbb\u0dd3",
)
_GLUED_FORMS = ("डेटाÉ", "डेटाé")  # "data" with a Latin letter glued on, in either case


@pytest.mark.parametrize(
    "forms,line",
    [
        (_LOAN_FORMS, "बैंक का {} चुकाना है"),  # "the loan from the bank is to be repaid"
        (_SISTER_FORMS, "আমার {} ঢাকায় থাকে"),  # "my sister lives in Dhaka"
        (_CRORE_FORMS, "ಒಂದು {} ರೂಪಾಯಿ"),  # "one crore rupees"
        (_SRI_FORMS, "{} ලංකාවට යන ගමන"),  # "the trip to Sri Lanka"
        (_GLUED_FORMS, "साझा {} ड्राइव पर है"),  # "the shared data is on the drive"
    ],
)
def test_the_notebook_search_finds_a_word_however_its_letters_are_written(tmp_path, forms, line):
    """A page and a question may each write a word's letters whole or in parts, with or
    without a joiner, and in either case."""
    store = MemoryStore(workspace=tmp_path)
    for page in forms:
        store.write_projects(f"# Active Projects\n\n- {line.format(page)}\n")
        for question in forms:
            rows = store.search(question, match_any=True, strict=True)
            assert [page in row["snippet"] for row in rows] == [True], ascii((page, question))


def test_a_lesson_topic_label_is_a_word_lesson_recall_ranks_on():
    """Lesson recall ranks rules on the alphanumeric split, where a whole Indic word is no
    term, so a topic labelled with whole words recalls as an empty query and never brings
    its rules back: the label words come from that split too."""
    rules = ["डेटाबेस बिल्ड जांच: बैकअप की जांच", "डेटाबेस बिल्ड जांच: बैकअप की जांच करें"]
    rows = [({"key": f"rule-{index}"}, text) for index, text in enumerate(rules)]

    [topic] = memory_lesson_topic_index.group(rows, rows, dim=0)
    query = memory_recall.recall_terms(" ".join(topic.label), marked_words=False)

    assert query
    assert all(query & memory_recall.recall_terms(rule, marked_words=False) for rule in rules)


def test_skill_index_terms_are_cut_again_when_marked_words_change(monkeypatch):
    """The skill index's probe holds Indic words, so its signature moves with how they are cut."""
    current = skill_search_index.tokenizer_signature()
    split_only = functools.partial(skill_search_index.recall_terms, marked_words=False)
    monkeypatch.setattr(skill_search_index, "recall_terms", split_only)
    assert skill_search_index.tokenizer_signature() != current
