"""The warm welcome's "Checking ..." caption cuts a long goal to 60 characters.

The cut counts code points, so it can land inside one visible character: between
a Devanagari or Bengali consonant and its vowel sign, between a flag's two
regional indicators, or right after an emoji's zero-width joiner. The caption
then shows a different syllable or a broken glyph. The repository's own rule
(``messaging/graphemes.py``) is that every cutter asks ``joins_previous`` before
it cuts. These tests count the captions whose goal was cut inside a grapheme
cluster; a goal that is short, or whose cut lands on a boundary, is shown as on
main.
"""

from __future__ import annotations

import unicodedata

import pytest

from kiro_crew.dashboard.warm_task_brief_checking import _MAX_GOAL_CHARS, checking_text
from kiro_crew.messaging.graphemes import joins_previous


def _shown_goal(caption: str, opener: str, closer: str) -> str:
    return caption.split(opener, 1)[1].rsplit(closer, 1)[0]


# Two sentences whose 59-code-point cut lands right after a virama, inside the
# conjunct "फ़्त" (Hindi) or "প্ত" (Bengali).
HINDI_BATCH = (
    "डैशबोर्ड पर नया लॉगिन पेज बनाओ और सभी टेस्ट पास करवाओ ताकि अगले हफ़्ते रिलीज़ हो सके"
    " और ग्राहकों को सूचना भेजो"
)
BENGALI_BATCH = (
    "ড্যাশবোর্ডে নতুন লগইন পেজ বানাও এবং সব টেস্ট পাস করাও যাতে আগামী সপ্তাহে রিলিজ হয়"
    " এবং গ্রাহকদের জানাও"
)


def _splits_a_conjunct(text: str, index: int) -> bool:
    """A cut right after a virama (combining class 9) and before a letter: the two
    consonants it joins are one conjunct in Hindi and Bengali."""
    return unicodedata.combining(text[index - 1]) == 9 and text[index].isalpha()


def _splits(goal: str, index: int) -> bool:
    return 0 < index < len(goal) and (
        joins_previous(goal, index) or _splits_a_conjunct(goal, index)
    )


def _cut_inside_a_cluster(goal: str, shown: str) -> bool:
    """Whether the caption's goal stops inside one of *goal*'s grapheme clusters."""
    assert shown.endswith("…")
    assert goal.startswith(shown[:-1])
    return _splits(goal, len(shown) - 1)


# A Hindi goal whose 59th code point is the vowel sign of "पास" (pass).
HINDI = "रिलीज़ के लिए डैशबोर्ड पर नया लॉगिन पेज बनाओ और सभी टेस्ट पास करवाओ ताकि"
# Each long goal: the 59-code-point cut lands inside a cluster.
CUT_INSIDE = {
    "hi": HINDI,
    "bn": "ড্যাশবোর্ডে নতুন লগইন পেজ বানাও এবং সব টেস্ট পাস করাও যাতে আগামী সপ্তাহে রিলিজ হয়"[2:],
    # Two flags at code points 56-59: the cut falls between the second pair.
    "en-flag": "Ship the localisation for every market we sell in today 🇯🇵🇺🇸 then",
    # A ZWJ emoji (woman technologist) right before the cut (joiner at code point 58).
    "en-zwj": "Hand the onboarding rewrite to the design team this week 👩\u200d💻 and",
    # "e" plus a combining acute accent: the accent is code point 59.
    "en-mark": "Fix the menu page so the special characters show right:cafe\u0301 au lait",
    # Right after a virama, between the two consonants of one conjunct.
    "hi-conjunct": HINDI_BATCH[9:],
    "bn-conjunct": BENGALI_BATCH[9:],
}


@pytest.mark.parametrize("name", sorted(CUT_INSIDE))
def test_a_long_goal_is_never_cut_inside_one_visible_character(name):
    goal = CUT_INSIDE[name]
    # Precondition: a plain code-point cut at 59 code points splits a cluster.
    assert len(goal) > _MAX_GOAL_CHARS
    assert _splits(goal, _MAX_GOAL_CHARS - 1)
    caption = checking_text(name.split("-")[0], goal, 2, 3, 1)
    shown = _shown_goal(caption, "“", "”")
    assert not _cut_inside_a_cluster(goal, shown), (name, caption)
    assert len(shown) <= _MAX_GOAL_CHARS


def test_a_realistic_batch_of_hindi_and_bengali_goals_counts_no_broken_cut():
    """Forty goal openings per script, each over 60 code points: count the
    captions that cut inside a cluster (a plain code-point cut breaks about a third)."""
    broken = 0
    total = 0
    for language, text in (("hi", HINDI_BATCH), ("bn", BENGALI_BATCH)):
        for start in range(40):
            goal = text[start:].strip()
            assert len(goal) > _MAX_GOAL_CHARS
            total += 1
            shown = _shown_goal(checking_text(language, goal, 1, 1, 0), "“", "”")
            broken += _cut_inside_a_cluster(goal, shown)
    assert broken == 0, f"{broken} of {total} captions cut a goal inside one character"


# Inputs the fix must leave as on main.
def test_short_goal_and_boundary_cut_read_as_before():
    assert checking_text("en", "Ship the fix", 2, 3, 1) == (
        "Checking 2 PRs on GitHub, 3 tasks, 1 chat for “Ship the fix”."
    )
    # A plain ASCII goal: a plain 59-code-point cut, trailing space stripped.
    goal = "word " * 40
    shown = _shown_goal(checking_text("en", goal, 0, 0, 0), "“", "”")
    assert shown == goal[: _MAX_GOAL_CHARS - 1].rstrip() + "…"
    # A CJK goal (no combining marks): cut at 59 code points, as before.
    zh = "修复" * 40
    shown = _shown_goal(checking_text("zh", zh, 0, 1, 0), "“", "”")
    assert shown == zh[: _MAX_GOAL_CHARS - 1] + "…"
    # A goal of exactly 60 code points is not cut.
    longest = "x" * _MAX_GOAL_CHARS
    assert _shown_goal(checking_text("en", longest, 0, 1, 0), "“", "”") == longest


def test_a_first_character_longer_than_the_room_is_left_out_whole():
    family = "👩" + "\u200d👩" * _MAX_GOAL_CHARS + " done"
    assert _shown_goal(checking_text("en", family, 1, 0, 0), "“", "”") == "…"
