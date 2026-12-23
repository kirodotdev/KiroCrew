"""A cut never lands between a virama and the consonant it links (Unicode 15.1, GB9c).

Devanagari, Bengali, Gujarati, Oriya, Telugu and Malayalam write a conjunct as
consonant + virama + consonant, and the reader sees one character (``क्ष``,
``ক্ষ``). The virama is a mark, so the shared rule already keeps it on the
consonant before it, but the consonant after it is a letter: a cut there ends one
message with a dead ``क्`` and opens the next with a bare ``ष``. Every cutter asks
``messaging.graphemes.joins_previous``, so the shared splitter, iMessage's plain
text, the queue receipt and the widget snapshot all show it. Spelled as escapes so
the code point under test is unambiguous.
"""

import unicodedata

import pytest

from kiro_crew.dashboard.widget_snapshot import cut_graphemes
from kiro_crew.imessage.plaintext import chunk_plaintext
from kiro_crew.messaging import graphemes
from kiro_crew.messaging.graphemes import joins_previous
from kiro_crew.messaging.queue_receipt import short
from kiro_crew.messaging.split import split_markdown_safe

KSHA = "\u0915\u094d\u0937"  # Devanagari KA + VIRAMA + SSA
LIMIT = 20


def _conjuncts() -> dict[str, str]:
    """KA + linker + SSA for each linker of the shared rule, by script name.

    Read from the rule's own set inside each test, so a linker added there gets
    a seam case with no edit here. Each of these scripts keeps KA and SSA at the
    same offset of its 128-code-point block.
    """
    conjuncts = {}
    for linker in graphemes._CONJUNCT_LINKERS:
        block = ord(linker) & ~0x7F
        script = unicodedata.name(linker).split()[0].lower()
        conjuncts[script] = chr(block + 0x15) + linker + chr(block + 0x37)
    assert {"devanagari", "bengali"} <= set(conjuncts)
    return conjuncts


def _seam_text(conjunct: str) -> str:
    """A line where a budget of ``LIMIT`` lands right after the virama."""
    return "a" * (LIMIT - 2) + conjunct + "b" * 30


def test_the_cut_never_lands_after_a_linking_virama() -> None:
    for script, conjunct in _conjuncts().items():
        text = _seam_text(conjunct)

        assert joins_previous(text, LIMIT), (script, "the consonant after the virama joins")
        for cutter in (split_markdown_safe, chunk_plaintext):
            chunks = cutter(text, LIMIT)
            assert "".join(chunks) == text
            assert any(conjunct in chunk for chunk in chunks), (script, cutter.__name__, chunks)


def test_a_hindi_paragraph_split_for_discord_keeps_every_conjunct_whole() -> None:
    """One long paragraph of Hindi prose at Discord's 2,000-character cap."""
    sentence = (
        "\u0915\u0943\u092a\u092f\u093e \u0907\u0938 \u0930\u093f\u092a\u094b\u0930"
        "\u094d\u091f \u0915\u0940 \u0938\u092e\u0940\u0915\u094d\u0937\u093e \u0915"
        "\u0930\u0947\u0902 \u0914\u0930 \u0905\u092a\u0928\u0947 \u0938\u0941\u091d"
        "\u093e\u0935 \u0938\u094d\u092a\u0937\u094d\u091f \u0930\u0942\u092a \u0938"
        "\u0947 \u0932\u093f\u0916\u0947\u0902\u0964 "
    )
    text = "".join(sentence[i:] + sentence[:i] for i in range(0, 120, 7)) * 12
    chunks = split_markdown_safe(text, 2000)

    assert len(chunks) > 3
    torn = [
        (a[-2:], b[:2])
        for a, b in zip(chunks, chunks[1:])
        if a.endswith("\u094d") and b[:1].isalpha()
    ]
    assert torn == []


def test_the_queue_receipt_does_not_end_in_half_a_conjunct() -> None:
    quoted = short("a" * 37 + KSHA + "b" * 10)

    assert not quoted.endswith("\u094d\u2026"), quoted


def test_the_widget_snapshot_counts_a_conjunct_as_one_character() -> None:
    text = "a" * 5 + KSHA + "b" * 10

    assert cut_graphemes(text, 7) == "a" * 5 + KSHA + "\u2026"


class TestLeftAsBefore:
    def test_a_virama_before_a_space_is_still_a_boundary(self) -> None:
        text = "\u0915\u094d \u0937"
        assert not joins_previous(text, 2)

    def test_a_virama_before_another_scripts_letter_is_still_a_boundary(self) -> None:
        text = "\u0915\u094da"
        assert not joins_previous(text, 2)

    def test_a_virama_before_another_indic_scripts_letter_is_still_a_boundary(
        self,
    ) -> None:
        """A Devanagari virama, then a Bengali consonant: two scripts, no conjunct."""
        text = "\u0915\u094d\u09b7"
        assert not joins_previous(text, 2)

    def test_a_malayalam_chillu_keeps_its_conjunct_whole(self) -> None:
        """``എൻ്റെ``: CHILLU N + VIRAMA + RRA reads as one conjunct."""
        text = "\u0d0e\u0d7b\u0d4d\u0d31\u0d46"
        assert joins_previous(text, 3)

    def test_a_malayalam_chillu_opens_no_conjunct_of_another_script(self) -> None:
        """CHILLU N + DEVANAGARI VIRAMA + SSA: two scripts, so the cut is clean."""
        assert not joins_previous("\u0d7b\u094d\u0937", 2)

    def test_a_bengali_ya_phala_after_a_vowel_letter_stays_whole(self) -> None:
        """``অ্যাপ`` (app): an independent vowel, a virama and YA show as one character."""
        text = "\u0985\u09cd\u09af\u09be\u09aa"
        assert joins_previous(text, 2)
        assert short("a" * 36 + text + "b" * 10).endswith("a\u2026")

    @pytest.mark.parametrize("vowel", ["\u0905", "\u0960"])
    def test_a_virama_before_an_independent_vowel_is_still_a_boundary(self, vowel: str) -> None:
        """``तत्अपि``: a vowel letter is no consonant, so no virama links it."""
        text = "\u0924\u0924\u094d" + vowel + "\u092a\u093f"
        assert not joins_previous(text, 3)
        assert short("a" * 36 + text + "b" * 10).endswith("\u0924\u094d\u2026")

    def test_a_virama_at_the_start_of_a_text_is_still_a_boundary(self) -> None:
        """No consonant before the virama, so nothing for the letter to join."""
        text = "\u094d\u0937"
        assert not joins_previous(text, 1)

    def test_the_tamil_pulli_is_not_a_linker(self) -> None:
        """Tamil's virama shows as a visible dot and is not a GB9c linker."""
        text = "\u0b95\u0bcd\u0bb7"
        assert not joins_previous(text, 2)

    def test_a_nukta_before_the_virama_still_links_the_conjunct(self) -> None:
        """PHA + NUKTA + VIRAMA + TA (``फ़्त``): the walk back skips the nukta."""
        text = "\u092b\u093c\u094d\u0924"
        assert joins_previous(text, 3)

    def test_the_virama_still_joins_its_consonant_as_before(self) -> None:
        text = "\u0915\u094d\u0937"
        assert joins_previous(text, 1)
