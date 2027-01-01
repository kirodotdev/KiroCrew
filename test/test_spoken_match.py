"""Rule 2 of the duplex voice contract: only the agent's own sentence is played.

``fixtures/duplex_spoken_replies.json``: 60 replies, each with every different text two
public speech-to-speech models wrote for it, in 420 turns. The rest is made by hand.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from kiro_crew.spoken_match import in_words, readable, says

REPLIES = json.loads(
    (Path(__file__).parent / "fixtures" / "duplex_spoken_replies.json").read_text("utf-8")
)
#: The two ways a turn went wrong: the model answered by itself, or said nothing.
NOT_THE_REPLY = ("I do not have that information.", "")
#: What makes 15 of the 60 replies more than words, whole numbers and sentence punctuation.
#: The set leans to numbers and paths on purpose.
IN_NOT_PLAIN = (
    "$",
    "~",
    "/",
    "_",
    ".json",
    ".ts",
    ".xlsx",
    ":45",
    ":07",
    ":05",
    "0.18",
    "1.2",
    "1,6",
)


def _reads(sentence: str) -> bool:
    return not any(part in sentence for part in IN_NOT_PLAIN)


@pytest.mark.parametrize(("sentence", "spoken"), REPLIES, ids=[r[0][:40] for r in REPLIES])
def test_what_real_models_said(sentence: str, spoken: list[str]) -> None:
    def same(text: str) -> bool:
        # One model leaves the mark between two Japanese sentences out.
        lost_a_mark = "。" in sentence[:-1] and "。" not in text
        return _reads(sentence) and text not in NOT_THE_REPLY and not lost_a_mark

    assert {s: says(sentence, s) for s in spoken} == {s: same(s) for s in spoken}
    assert readable(sentence) is _reads(sentence)


def test_three_quarters_of_the_replies_are_plain() -> None:
    assert sum(_reads(sentence) for sentence, _ in REPLIES) == 45


@pytest.mark.parametrize(
    ("sentence", "spoken"),
    [
        ("The tests  passed.", " The tests\npassed. "),
        ("The tests passed.", "The tests passed"),
        ("The tests passed", "The tests passed."),
        ("I can’t, it’s locked.", "I can't, it's locked."),
        ("She said “go on” twice.", 'She said "go on" twice.'),
        ("你说的“时间”是指哪一个？", "你说的“时间”是指哪一个？"),
        ("他说：“好，走吧。”", '他说："好，走吧。"'),
        ("按“OK”键。", "按“OK”键。"),
        ("他说“OK!”就走了。", "他说“OK!”就走了。"),
        ("There are 0 left.", "There are zero left."),
        ("12 of 38 failed.", "Twelve of thirty-eight failed."),
        ("I ran 1606 tests.", "I ran one thousand six hundred six tests."),
        ("I ran 1606 tests.", "I ran one thousand six hundred and six tests."),
        ("It took 40 MB, no more.", "It took forty MB, no more."),
        ("你有 3 个文件，请看。", "你有 3 个文件，请看"),
    ],
)
def test_what_may_differ(sentence: str, spoken: str) -> None:
    assert says(sentence, spoken)


@pytest.mark.parametrize(
    ("sentence", "spoken"),
    [
        # negation, words and names
        ("I could not find it.", "I could find it."),
        ("I didn't send it.", "I did send it."),
        # two written words stay two: no folding, no accent, ligature or width taken away
        ("Die Maße stimmen.", "Die Masse stimmen."),
        ("The ﬁle is open.", "The file is open."),
        # a word is one word: nothing splits or joins it
        ("The files are NOWHERE.", "The files are now here."),
        ("The a p i is up.", "The API is up."),
        ("The build passed. The tests failed.", "The build passed."),
        # an inner mark and a capital are part of the text
        ("No, change is required.", "No change is required."),
        ("Twenty-six are left.", "Twenty six are left."),
        ("The display reports mHz.", "The display reports MHz."),
        ("Continue?", "Continue."),
        ("Continue?", "Continue"),
        ("继续吗？", "继续吗"),
        # a number in words beside its neighbours is another number, or none
        ("Of the 20 one failed.", "Of the twenty one failed."),
        ("In 2000 five tests failed.", "In two thousand five tests failed."),
        ("I ran 20 one-hour tests.", "I ran twenty one-hour tests."),
        ("Rooms 100 and 5 are free.", "Rooms one hundred and five are free."),
        ("Rooms twenty 5.", "Rooms twenty five."),
        ("Of one hundred 5 failed.", "Of one hundred five failed."),
        ("No 1 is ready.", "No one is ready."),
        ("Ask the 20 first users.", "Ask the twenty first users."),
        ("Read the 100 fifteenth-place notes.", "Read the one hundred fifteenth-place notes."),
        ("The，no 1000 twenty，5 left.", "The，no one thousand twenty，5 left."),
        ("Stop", "Stop?"),
        ("The API is up.", "The A P I is up."),
        # digits and units
        ("Line 212 fails.", "Line two twelve fails."),
        ("Rooms 20 5.", "Rooms twenty five."),
        ("Wait 10s between attempts.", "Wait tens between attempts."),
        ("Take the A1 road.", "Take the Aone road."),
        # other scripts, and nothing at all
        ("我不能发送。", "我能发送。"),
        ("Done.", ""),
        ("", "Done."),
        ("...", "..."),
    ],
)
def test_another_text_never_passes(sentence: str, spoken: str) -> None:
    assert not says(sentence, spoken)


#: Every sign a keyboard has, the ones agents write, and characters that look like others.
BRACKETS = "()[]{}<>（）［］｛｝【】〔〕「」『』《》〈〉⟨⟩⦅⦆"
SIGNS = "#$%&*+-/<=>@\\^_`|~{}§±×÷−–—≈≠≤≥°€£¥→•"
LOOKALIKES = "⒈⑴①²⁵½٥०５㎎ﬁⒶ😀"


@pytest.mark.parametrize("sign", [*SIGNS, *LOOKALIKES, *".,?!;:'\"()[]", "e-1", "!=", "->"])
@pytest.mark.parametrize("place", ["x {} 5", "x{}5", "5{}x", "5 {} 3", "5{}3", "x {}5", "5{} x"])
def test_a_sentence_with_a_sign_in_it_is_not_read(sign: str, place: str) -> None:
    """Not even by its own text, so no reading of a sign has to be right. A mark that ends a
    word is the one exception, and it changes no number beside it."""
    written = f"Set {place.format(sign)} now."
    ends_a_word = place == "5{} x" and sign in ".,?!;:"
    assert says(written, written) is readable(written) is ends_a_word
    assert not says("Set x 5 now.", written)


@pytest.mark.parametrize(
    "sentence",
    [
        "Calculate 2 (3 and 4).",
        "计算2乘以（3加4）。",
        "比分是3：2。",
        "比分是3： 2。",
        "Score 3: 2 now.",
        "Step 5\u20e3 is done.",
        "Use a\u20e0 now.",
        "A 5\u02ba pipe.",
        "一共2，5个。",
        'A 5" pipe.',
        "长5”的管子。",
        "按“12”键。",
        "5“时间”到了。",
        "他说“5.”就走了。",
        "他说OK!就走了。",
        "时间”5”到了。",
        'Say "no"ok now.',
        "Pay $٥٠٠دولار now.",
    ],
)
def test_a_bracket_or_a_mark_beside_a_number_is_not_read(sentence: str) -> None:
    assert not says(sentence, sentence)


@pytest.mark.parametrize("bracket", BRACKETS)
@pytest.mark.parametrize("place", ["{}open it now.", "Open {}it now.", "打开它{}。"])
def test_a_sentence_with_a_bracket_is_not_read(bracket: str, place: str) -> None:
    written, without = place.format(bracket), place.format("")
    assert not (says(written, written) or says(written, without) or says(without, written))


def test_it_never_raises() -> None:
    pick = random.Random(7).choice
    pool = [*"ab 5.0,'\"-()$:/%", *LOOKALIKES, "\u0301", chr(0xD800), "9" * 5000, "\n", "あ"]
    for _ in range(3000):
        left, right = ("".join(pick(pool) for _ in range(6)) for _ in range(2))
        assert says(left, right) in (True, False)
        assert says(left, left) is readable(left)


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("1, Pull weeds.", "one, Pull weeds."),
        ("21. Water 3 plants.", "twenty one. Water three plants."),
        ("Room 105 is free.", "Room one hundred five is free."),
        # Not a number by itself, or not one that English words stand for.
        ("10s, 3.5, 9:30 and 007.", "10s, 3.5, 9:30 and 007."),
        ("No numbers here.", "No numbers here."),
        ("1\uff0c\u62d4\u8349\u3002", "1\uff0c\u62d4\u8349\u3002"),
        ("", ""),
    ],
)
def test_a_line_as_text_to_speech_reads_it(text: str, spoken: str) -> None:
    assert in_words(text) == spoken
