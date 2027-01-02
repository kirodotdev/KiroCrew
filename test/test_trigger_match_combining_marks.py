"""Trigger words written with combining marks stay whole words.

``\\w`` leaves combining marks out, so a Hindi, Bengali or Tamil word split at
every vowel sign and virama into single consonants, and ordinary text shares
those consonants: a trigger such as ``टेस्ट`` ("test") matched a message about
booking a taxi. A mark belongs to the word it sits in, and text and triggers
are compared in one Unicode form, so a word typed with a separate accent or
nukta is the same word as its precomposed spelling.
"""

from __future__ import annotations

import pytest

from kiro_crew.trigger_match import rank_triggered, trigger_score, words_of

QA = ("qa crew", "टेस्ट, test")
TRAVEL = ("travel crew", "टैक्सी बुक, यात्रा")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # "book a taxi to the station": only the travel crew.
        ("स्टेशन के लिए टैक्सी बुक करो", [("travel crew", 1.0)]),
        # "please run all the tests": only the QA crew.
        ("कृपया सारे टेस्ट चलाओ", [("qa crew", 1.0)]),
    ],
)
def test_a_hindi_task_ranks_only_the_crew_whose_word_it_holds(
    text: str, expected: list[tuple[str, float]]
) -> None:
    assert rank_triggered(text, [QA, TRAVEL]) == expected


def test_a_hindi_word_is_one_word_not_its_consonants() -> None:
    assert words_of("डेटाबेस") == {"डेटाबेस", "=डेटाबेस"}


@pytest.mark.parametrize(
    ("trigger", "unrelated", "related"),
    [
        # Bengali "database" against "buy a ticket at the bus station".
        ("ডাটাবেস", "বাস স্টেশনে টিকিট কাটো", "ডাটাবেস ব্যাকআপ নাও"),
        # Hindi "database" against "book a time to see the doctor".
        ("डेटाबेस", "डॉक्टर से मिलने का समय बुक करो", "डेटाबेस का बैकअप लो"),
        # Tamil "database" against "where is the bus stop".
        ("டேட்டாபேஸ்", "பஸ் ஸ்டாப் எங்கே", "டேட்டாபேஸ் பேக்கப்"),
    ],
)
def test_an_indic_trigger_matches_its_word_and_not_unrelated_text(
    trigger: str, unrelated: str, related: str
) -> None:
    assert rank_triggered(unrelated, [("bot", trigger)]) == []
    assert rank_triggered(related, [("bot", trigger)]) == [("bot", 1.0)]


def test_a_form_with_a_case_ending_is_a_word_of_its_own() -> None:
    # "back up the database" in the genitive: a trigger matches it when it lists that form.
    text = "ডাটাবেসের ব্যাকআপ নাও"
    assert rank_triggered(text, [("bot", "ডাটাবেস")]) == []
    assert rank_triggered(text, [("bot", "ডাটাবেস, ডাটাবেসের")]) == [("bot", 1.0)]


def test_a_hindi_negative_does_not_veto_on_unrelated_text() -> None:
    # "deploy, and call a taxi to the station": no test word, so no veto.
    words = words_of("deploy करो, स्टेशन पर टैक्सी बुला दो")
    assert trigger_score("deploy, !टेस्ट", words) == (1.0, False)


def test_a_decomposed_spelling_matches_its_precomposed_form() -> None:
    # "café" typed with a separate accent, and ज़ typed as one code point
    # against ज followed by a nukta ("important work").
    assert trigger_score("caf\u00e9", words_of("cafe\u0301 au lait")) == (1.0, False)
    assert trigger_score("\u095bरूरी काम", words_of("\u091c\u093cरूरी काम है")) == (1.0, False)
