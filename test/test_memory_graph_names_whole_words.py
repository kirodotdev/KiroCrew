"""A topic is named from whole words (memory_graph_names.text_terms): a word with
an accented letter (``café``, ``Zürich``, ``résumé``) stays one word, so no piece
of it makes a phrase; only a word in the Latin script makes a phrase, read in
its plain letters, as the stop words are English; and plain ASCII text gives the
phrases ``main`` gave, whose reader is copied below as it was."""

from __future__ import annotations

import re
import unicodedata

from hypothesis import given, settings
from hypothesis import strategies as st
from test_memory_graph_title_properties import _one_sentence

from kiro_crew import memory_graph_layout as gl
from kiro_crew import memory_graph_names as names


def _main_text_terms(text: str) -> set[str]:
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", text or "")]
    keep = [
        w if len(w) >= 3 and w not in names.STOPWORDS and w not in names.DANGLING else None
        for w in words
    ]
    return {f"{a} {b}" for a, b in zip(keep, keep[1:]) if a and b and a != b and "'" not in a + b}


def test_a_word_with_an_accented_letter_stays_one_word() -> None:
    cases = {
        "Zürich office lease renewal": {"zürich office", "office lease", "lease renewal"},
        "Café opening hours: we open at 7 am": {"café opening", "opening hours"},
        "Updated the résumé review checklist": {"résumé review", "review checklist"},
        "Prüfung Ergebnis gespeichert": {"prüfung ergebnis", "ergebnis gespeichert"},
        # A soft hyphen, a word joiner or a variation selector inside a word shows nothing.
        "Zü\u00adrich office lease": {"zürich office", "office lease"},
        "Zü\u2060rich office": {"zürich office"},
        "deploy\ufe0f pipeline fix": {"deploy pipeline", "pipeline fix"},
        "Zü\u200crich office": {"zürich office"},
        # A modifier letter (U+02BB) is part of a Latin word; the floor counts
        # letters, so "İş" (lower case: i, a dot mark, ş) is two letters.
        "Oʻzbekiston office lease": {"oʻzbekiston office", "office lease"},
        "Visit Hawaiʻi office": {"visit hawaiʻi", "hawaiʻi office"},
        "İş planı review": {"planı review"},
    }
    for text, phrases in cases.items():
        assert names.text_terms(text) == phrases, text


def test_a_word_reads_as_its_plain_letters() -> None:
    # A fullwidth or mathematical letter reads as the letter it shows, and a
    # decomposed accent (e + U+0301) as the letter it makes, so "ｔｈｅ" is the
    # stop word "the": the phrases are those of the plain text, and plain ASCII
    # text reads as main read it.
    bold_the = "\U0001d42d\U0001d421\U0001d41e"  # "the" in mathematical bold
    bold_deploy = "\U0001d41d\U0001d41e\U0001d429\U0001d425\U0001d428\U0001d432"
    cases = {
        "pipeline ｔｈｅ review": set(),
        "ｆｏｒ ｔｈｅ ｒｅｌｅａｓｅ": set(),
        "ｄｅｐｌｏｙ pipeline fix": {"deploy pipeline", "pipeline fix"},
        f"{bold_the} {bold_deploy} plan": {"deploy plan"},
        "Cafe\u0301 opening hours": {"café opening", "opening hours"},
    }
    for text, phrases in cases.items():
        assert names.text_terms(text) == phrases, text
        plain = unicodedata.normalize("NFKC", text)
        assert names.text_terms(plain) == phrases, plain
        if plain.isascii():
            assert _main_text_terms(plain) == phrases, plain


def test_only_a_latin_word_makes_a_phrase_beside_other_scripts_digits_and_emoji() -> None:
    cases = {
        # The stop words are English, so a word of another script makes no phrase:
        # "для того" (in order to) or "για την" (for the) would name a topic.
        "Развертывание для того чтобы стейджинга": set(),
        "Οδηγός για την ανάπτυξη": set(),
        # Such a word is passed over whole, as punctuation is: no piece of it pairs.
        "deploy Откат pipeline": {"deploy pipeline"},
        "RayОткатSDO review": set(),
        # A word that mixes Latin letters with another script's (a Cyrillic "О",
        # the micro sign) makes no phrase and parts the words beside it.
        "deploy RayОткатSDO review": set(),
        "latency µs budget": set(),
        "deploy pipelineが完了": {"deploy pipeline"},
        "Playwrightのtest failures": {"playwright test", "test failures"},
        # A digit or an underscore ends a word; an emoji or a keycap is passed over.
        "café_menu v2 pricing": {"café menu"},
        "\U0001f680 café launch \U0001f389 plan": {"café launch", "launch plan"},
        "1\ufe0f\u20e3 café menu": {"café menu"},
    }
    for text, phrases in cases.items():
        assert names.text_terms(text) == phrases, text


def test_a_sign_of_another_script_in_a_latin_word_parts_the_words_beside_it() -> None:
    # A modifier letter of another script (the Arabic small waw U+06E5, the
    # tatweel U+0640) spells its word as a letter of that script, so the word
    # mixes scripts: it makes no phrase and parts the words beside it. A Latin
    # modifier letter (U+02BB) only marks its word.
    cases = {
        "latency deploy\u06e5review budget": set(),
        "server\u0640 deploy plan": {"deploy plan"},
        "deploy Oʻzbekiston office": {"deploy oʻzbekiston", "oʻzbekiston office"},
    }
    for text, phrases in cases.items():
        assert names.text_terms(text) == phrases, text


def _whole(low: str, word: str) -> bool:
    """True when *word* stands in *low* as a whole word: no letter of a spaced
    script before it (past the marks that sit on that letter), and no letter or
    mark of one right after it."""

    def spaced(ch: str) -> bool:
        return unicodedata.category(ch)[0] in "LM" and not names._SPACELESS_LETTER.match(ch)

    for m in re.finditer(re.escape(word), low):
        start = m.start()
        while start and unicodedata.category(low[start - 1]).startswith("M"):
            start -= 1
        before, after = low[start - 1 : start], low[m.end() : m.end() + 1]
        if not (before and spaced(before)) and not (after and spaced(after)):
            return True
    return False


#: What a reader never sees inside a word: a soft hyphen, a zero-width joiner or
#: non-joiner, a word joiner, a byte-order mark and the variation selectors.
_UNSEEN = re.compile("[\u00ad\u200c\u200d\u2060\ufeff\ufe00-\ufe0f\U000e0100-\U000e01ef]")


def _latin(word: str) -> bool:
    """True for a word spelt in Latin letters: the letters it shows (NFKC), past
    the modifier letters, are all Latin ones."""
    shown = unicodedata.normalize("NFKC", word)
    letters = [
        ch
        for ch in shown
        if unicodedata.category(ch)[0] == "L"
        and not unicodedata.name(ch, "").startswith("MODIFIER LETTER ")
    ]
    return bool(letters) and all(unicodedata.name(ch, "").startswith("LATIN ") for ch in letters)


@settings(max_examples=500, deadline=None)
@given(_one_sentence)
def test_every_phrase_is_made_of_whole_latin_words_of_its_text(text: str) -> None:
    # Read as a person sees it: a joiner or a variation selector shows nothing,
    # and a letter reads as it shows (NFKC).
    seen = unicodedata.normalize("NFKC", _UNSEEN.sub("", text)).lower()
    for phrase in names.text_terms(text):
        assert all(_whole(seen, w) and _latin(w) for w in phrase.split(" ")), (text, phrase)


_ascii_text = st.lists(
    st.tuples(
        st.sampled_from(
            ["Deploy", "pipeline", "check-runs", "per_page", "reviewer's", "v2", "the", "OK"]
            + ["conflict", "markers", "Rebase", "x", "pr42", "Staging", "renewal"]
        ),
        # Any ASCII at all between them: punctuation, digits, controls, letters.
        st.text(st.characters(max_codepoint=0x7F), max_size=3),
    ),
    max_size=12,
).map(lambda parts: "".join(atom + gap for atom, gap in parts))


@settings(max_examples=500, deadline=None)
@given(_ascii_text)
def test_ascii_text_gives_the_phrases_main_gave(text: str) -> None:
    assert names.text_terms(text) == _main_text_terms(text), text


def test_the_graph_names_a_topic_by_the_whole_accented_word() -> None:
    errands = ["badge access", "wifi password", "lease renewal", "desk booking", "fire drill"]
    texts = {f"a{i}": f"Zürich office {errands[i % 5]}" for i in range(40)}
    texts |= {f"b{i}": f"Café opening hours: we open at {7 + i % 3} am" for i in range(40)}
    nodes = {r: gl.Placed("episode", 0.0, 0.0, int(r[0] == "b"), "vector", []) for r in texts}
    clusters = [gl.Cluster(c, 0.0, 0.0, 1.0, 40) for c in (0, 1)]
    gl._label_clusters(clusters, nodes, {}, texts)
    # On main these topics are named "Rich Office" and "Caf Opening".
    assert [c.label for c in clusters] == ["Zürich Office", "Café Opening"]


def test_a_topic_of_cyrillic_text_is_not_named_by_its_function_words() -> None:
    words = [stem + end for stem in ("бар", "вел", "гор", "дым", "жар") for end in "аеиоу"]
    texts = {
        f"{k}-{i}": f"Сегодня {words[(i + k) % 25]} {words[(3 * i + k + 1) % 25]}"
        + (" для того чтобы " if k == 0 else " ")
        + words[(7 * i + k) % 25]
        for k in range(4)
        for i in range(20)
    }
    nodes = {r: gl.Placed("episode", 0.0, 0.0, int(r[0]), "vector", []) for r in texts}
    clusters = [gl.Cluster(c, 0.0, 0.0, 1.0, 20) for c in range(4)]
    gl._label_clusters(clusters, nodes, {}, texts)
    # As on main, the topic takes its first memory's title, not "Для Того".
    assert clusters[0].label == gl.topic_name([names.memory_title(texts["0-0"])])
