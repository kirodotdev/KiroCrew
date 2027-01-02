def _clip_clusters(text: str, limit: int) -> str:
    # Imported per call, so a tree without the helper fails each test instead of collection.
    from kiro_crew.dashboard.handlers.hooks import _clip_clusters as clip

    return clip(text, limit)


def test_clip_keeps_zwj_family_whole():
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    assert _clip_clusters("ab" + family, 3) == "ab"
    assert _clip_clusters("ab" + family, 2 + len(family)) == "ab" + family


def test_clip_keeps_flag_and_combining_mark_whole():
    assert _clip_clusters("a\U0001f1ee\U0001f1f3", 2) == "a"
    assert _clip_clusters("ae\u0301", 2) == "a"


def test_clip_short_text_unchanged():
    assert _clip_clusters("abc", 5) == "abc"


def test_clip_gives_an_ellipsis_when_the_first_cluster_is_too_long():
    assert _clip_clusters("e" + "\u0301" * 100, 10) == "..."
