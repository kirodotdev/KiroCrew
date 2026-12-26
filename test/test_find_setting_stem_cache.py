"""find_setting stems each Settings registry row once, not on every call.

The registry is packaged data read once per process, and a row's stems depend
only on the row's text, so the calls of one turn (and of every later turn) can
share them. Only the query's own words are new on each call.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import change_cards as cards


def _synthetic_registry(rows: int) -> tuple[dict[str, str], ...]:
    return tuple(
        {
            "id": f"group-{i % 7}.widget-{i}",
            "label": f"Widget {i}",
            "tab": "chat",
            "description": f"Sets how widget number {i} looks in the chat.",
        }
        for i in range(rows)
    )


@pytest.mark.parametrize("rows", [None, 100, 1500], ids=["packaged", "100-rows", "1500-rows"])
def test_find_setting_stems_the_registry_rows_once_across_calls(
    monkeypatch: pytest.MonkeyPatch, rows: int | None
) -> None:
    if rows is not None:
        entries = _synthetic_registry(rows)
        monkeypatch.setattr(cards, "settings_registry", lambda: entries)
    stemmed: list[str] = []
    real_stem = cards._stem

    def _counting(word: str) -> str:
        stemmed.append(word)
        return real_stem(word)

    monkeypatch.setattr(cards, "_stem", _counting)
    cards.find_settings("widget chat")
    stemmed.clear()
    cards.find_settings("number 7")
    cards.find_settings("how does the chat look")
    # Only the two queries' own words are new: number, chat and look ("7" is
    # one character and the question words are dropped).
    assert sorted(stemmed) == ["chat", "look", "number"], (
        f"{len(stemmed)} word stems for 2 more find_setting calls over "
        f"{len(cards.settings_registry())} registry rows; the first call already "
        "stemmed every row, so only the query words are new"
    )
