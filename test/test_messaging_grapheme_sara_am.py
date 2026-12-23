"""A cut never lands before Thai SARA AM or Lao AM, which Unicode files as letters.

U+0E33 THAI CHARACTER SARA AM and U+0EB3 LAO VOWEL SIGN AM are general category
Lo, yet their Grapheme_Cluster_Break is SpacingMark (UAX #29 rule GB9a): ``ทำ``
("do"), ``น้ำ`` ("water") and ``คำ`` ("word") are each one character to a reader.
``messaging.graphemes.joins_previous`` keeps every Mn, Mc and Me mark on its base
but reads these two as letters, so a cut before them ends one message with a bare
consonant and opens the next with the vowel on a dotted circle. Thai has no spaces
between words, so every cut in a Thai paragraph is a hard cut. Spelled as escapes
so the code point under test is unambiguous.
"""

import unicodedata

from kiro_crew.dashboard.widget_snapshot import cut_graphemes
from kiro_crew.imessage.plaintext import chunk_plaintext
from kiro_crew.messaging import graphemes
from kiro_crew.messaging.graphemes import joins_previous
from kiro_crew.messaging.queue_receipt import short
from kiro_crew.messaging.split import split_markdown_safe

THAM = "\u0e17\u0e33"  # THO THAHAN + SARA AM: "do"
NAM = "\u0e19\u0e49\u0e33"  # NO NU + MAI THO + SARA AM: "water"
LIMIT = 20


def _clusters() -> dict[str, str]:
    """The first consonant of each script's block + AM, for each AM of the shared rule.

    Read from the rule's own set inside each test, so an AM added there gets a
    seam case with no edit here; "water" adds a tone mark between the two.
    """
    clusters = {}
    for am in graphemes._SPACING_LETTERS:
        script = unicodedata.name(am).split()[0].lower()
        clusters[script] = chr((ord(am) & ~0x7F) + 1) + am
    assert {"thai", "lao"} <= set(clusters)
    clusters["thai_with_tone"] = NAM
    return clusters


def test_the_cut_never_lands_before_am() -> None:
    for kind, cluster in _clusters().items():
        text = "a" * (LIMIT - len(cluster) + 1) + cluster + "b" * 30

        assert joins_previous(text, LIMIT), (kind, "AM joins the consonant before it")
        for cutter in (split_markdown_safe, chunk_plaintext):
            chunks = cutter(text, LIMIT)
            assert "".join(chunks) == text
            assert any(cluster in chunk for chunk in chunks), (kind, cutter.__name__, chunks)


def test_a_thai_paragraph_split_for_discord_never_opens_a_message_with_am() -> None:
    """One paragraph of Thai prose at Discord's 2,000-character cap."""
    words = [
        "\u0e01\u0e32\u0e23\u0e17\u0e33\u0e07\u0e32\u0e19",  # work
        "\u0e2a\u0e33\u0e04\u0e31\u0e0d",  # important
        "\u0e19\u0e49\u0e33",  # water
        "\u0e04\u0e33\u0e41\u0e19\u0e30\u0e19\u0e33",  # advice
        "\u0e01\u0e33\u0e2b\u0e19\u0e14",  # set
        "\u0e23\u0e30\u0e1a\u0e1a",  # system
    ]
    text = "".join(words[(i * 7) % len(words)] + words[(i * 3) % len(words)] for i in range(600))
    chunks = split_markdown_safe(text, 2000)

    assert len(chunks) > 3
    assert [c[:2] for c in chunks if c.startswith("\u0e33")] == []


def test_the_queue_receipt_keeps_am_on_its_consonant() -> None:
    quoted = short("a" * 38 + THAM + "b" * 10)

    assert not quoted.endswith("\u0e17\u2026"), quoted


def test_the_widget_snapshot_counts_tham_as_one_character() -> None:
    assert (
        cut_graphemes("a" * 5 + "\u0e17\u0e33" + "b" * 10, 7) == "a" * 5 + "\u0e17\u0e33" + "\u2026"
    )


class TestLeftAsBefore:
    def test_a_thai_consonant_after_a_consonant_is_still_a_boundary(self) -> None:
        assert not joins_previous("\u0e17\u0e33\u0e07", 2)

    def test_sara_aa_a_separate_vowel_letter_is_still_a_boundary(self) -> None:
        """U+0E32 SARA AA is Lo with Grapheme_Cluster_Break Other."""
        assert not joins_previous("\u0e01\u0e32", 1)

    def test_a_thai_tone_mark_still_joins(self) -> None:
        assert joins_previous("\u0e19\u0e49", 1)
