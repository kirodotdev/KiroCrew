"""A recall's ``fit`` walk counts the "… [truncated]" marker a clipped episode renders with.

An episode longer than ``EPISODIC_BLOCK_TEXT_CHARS`` (1,500) renders as its first 1,500
characters plus the ``… [truncated]`` marker (``memory_recall.bound_recall_payload``). When
``fit`` sizes that line without the marker, a recall whose episodes fill the budget to within
the marker's 13 characters renders past the cap, and the payload bound then halves the longest
episode (1,500 -> 750 characters) although the budget had room for all but a few of them.
"""

from __future__ import annotations

import pytest
from member_memory_helpers import env  # noqa: F401  (fixture)

from kiro_crew import memory_recall
from kiro_crew.vector_memory import EPISODIC_BLOCK_TEXT_CHARS

_MARKER = "… [truncated]"


@pytest.mark.parametrize("name", ["", "member-alice"])
def test_a_clipped_episode_is_not_halved_when_the_budget_holds_its_clip(env, name):  # noqa: F811
    store = env.tiers[name]
    cap = 3000
    long_text = ("PostgreSQL database decision alpha. " + "Detail line number. " * 100)[:1800]
    assert store.write_episodic(long_text, importance=1.0, defer_embedding=True)
    alone = store.recall("PostgreSQL database", cap=cap)
    line = alone["episodic_context"].splitlines()[1]
    assert line.endswith(_MARKER)
    head = len(line) - EPISODIC_BLOCK_TEXT_CHARS - len(_MARKER)

    # A second, shorter episode sized so both lines fit the episode budget when the marker
    # is left out of the count, and overrun it by 8 characters when it is counted.
    budget = cap - memory_recall.CONTEXT_WRAPPER_CHARS
    rest = budget - (head + EPISODIC_BLOCK_TEXT_CHARS + 1)
    short_len = rest - 5 - head - 1
    short_text = ("PostgreSQL database note beta. " + "Other words here. " * 200)[:short_len]
    assert store.write_episodic(short_text, importance=0.9, defer_embedding=True)

    result = store.recall("PostgreSQL database", cap=cap)
    by_text = {row["text"][:32]: row for row in result["retrieval"]["episodes"]}
    assert set(by_text) == {long_text[:32], short_text[:32]}
    kept = by_text[long_text[:32]]["text"].removesuffix(_MARKER)
    assert result["total_chars"] <= cap
    # The budget is 8 characters short of both whole lines, so the long episode loses at
    # most a marker's worth of its clip, never half of it.
    assert len(kept) >= EPISODIC_BLOCK_TEXT_CHARS - len(_MARKER), (
        f"the {len(long_text)}-character episode shows {len(kept)} characters; "
        f"the payload used {result['total_chars']} of {cap}"
    )
    assert kept in result["episodic_context"]
    assert result["retrieval"].get("omitted_for_payload_budget", 0) == 0


def test_context_line_ends_a_truncated_body_with_one_marker() -> None:
    """The one line format the payload renders and ``fit`` sizes."""
    episode = {"id": "ep:1", "created_at": "2026-12-01T10:00:00+00:00", "text": "abc"}
    head = memory_recall.context_line_head(episode, episodic=True)
    assert memory_recall.context_line(episode, episodic=True) == f"{head}abc\n"
    clipped = {**episode, "text_truncated": True}
    assert memory_recall.context_line(clipped, episodic=True) == f"{head}abc{_MARKER}\n"
    marked = {**clipped, "text": f"abc{_MARKER}"}
    assert memory_recall.context_line(marked, episodic=True) == f"{head}abc{_MARKER}\n"
    fact = {"id": "key:a.b", "snippet": "a.b: c", "snippet_truncated": True}
    fact_head = memory_recall.context_line_head(fact, episodic=False)
    assert memory_recall.context_line(fact, episodic=False) == f"{fact_head}a.b: c{_MARKER}\n"


@pytest.mark.parametrize("clip_end", ["", _MARKER], ids=["plain", "clip-ends-in-marker"])
@pytest.mark.parametrize("name", ["", "member-alice"])
def test_the_first_of_two_long_episodes_keeps_its_clip(env, name, clip_end):  # noqa: F811
    """Two 1,900-character episodes, the size an imported memory file is cut into.

    ``fit`` cuts the second one to fill the rest of the budget exactly, so the payload
    uses the whole cap only when each line was counted as it renders: a marker left
    out is an overrun, and one counted on a clip that already ends in it is a shortfall.
    """
    store = env.tiers[name]
    cap = 3000
    for words, importance in (("Detail line number. ", 1.0), ("Other words here. ", 0.9)):
        text = (f"PostgreSQL database {words}" + words * 120)[:1900]
        clip = EPISODIC_BLOCK_TEXT_CHARS - len(clip_end)
        text = text[:clip] + clip_end + text[clip : 1900 - len(clip_end)]
        assert store.write_episodic(text, importance=importance, defer_embedding=True)

    result = store.recall("PostgreSQL database", cap=cap)

    first, second = result["retrieval"]["episodes"]
    assert first["text"].endswith(clip_end)
    assert len(first["text"]) == EPISODIC_BLOCK_TEXT_CHARS, (
        f"the first episode shows {len(first['text'])} characters; "
        f"the payload used {result['total_chars']} of {cap}"
    )
    assert result["total_chars"] == cap
    assert second["text"].endswith(_MARKER)
    assert first["text"] in result["episodic_context"]
    assert result["episodic_context"].count(_MARKER) == 2
