from kiro_crew.dashboard.chat_utils_display import _cut_preview


def test_cut_preview_keeps_zwj_sequence_whole():
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    assert _cut_preview("ab" + family + "z", 3) == "ab…"
    assert _cut_preview("ab" + family + "z", 2 + len(family)) == "ab" + family + "…"


def test_cut_preview_does_not_split_a_flag():
    flag = "\U0001f1ee\U0001f1f3"
    assert _cut_preview("ab" + flag + "z", 3) == "ab…"


def test_cut_preview_short_text_unchanged():
    assert _cut_preview("abc", 3) == "abc"
