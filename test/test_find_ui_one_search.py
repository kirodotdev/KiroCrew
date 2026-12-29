"""find_ui searches once when the dashboard shows the language it already labelled in.

A find_ui call searches, asks the user's tab once (the answer carries the
dashboard's language), and then searches again to label the results in that
language. When the dashboard's language reads the question and writes the
labels in the same locales as the first search, the second search scores and
records the same locations, so only the answer's locale fields change.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import guide_catalog, mcp_guide, ui_index


def _index(tmp_path: Path, n: int) -> Path:
    """An index of *n* pages, every one labelled "Widget" in English."""
    payload = {
        "schema_version": 1,
        "input_digest": "sha256:test",
        "coverage": {"scope": "test"},
        "locales": ["en"],
        "surfaces": ["chat"],
        "locations": [
            {
                "id": f"page.w{i:04d}",
                "kind": "page",
                "label_key": "k.widget",
                "placements": [
                    {
                        "surface_id": "chat",
                        "route": f"/w{i}",
                        "parent_ids": [],
                        "entry_kind": "rail",
                        "requires": [],
                    }
                ],
            }
            for i in range(n)
        ],
        "labels": {"en": {"k.widget": "Widget"}},
    }
    path = tmp_path / "ui-index.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _no_auto_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    no_auto = tmp_path / "no-auto-tier.json"
    monkeypatch.setattr(ui_index, "AUTO_INDEX_PATH", no_auto)
    monkeypatch.setattr(guide_catalog, "_UI_AUTO_INDEX_PATH", no_auto)


def _dashboard_shows(monkeypatch: pytest.MonkeyPatch, shown: str) -> list[str]:
    """The tab answers every observation with *shown*; returns the paths asked."""
    asked: list[str] = []

    def post(path: str, *_a: Any, **_k: Any) -> dict[str, Any]:
        asked.append(path)
        return {"status": "not_observed", "reason": "no_tab", "ui_lang": shown}

    def get(path: str, *_a: Any, **_k: Any) -> dict[str, Any]:
        asked.append(path)
        return {"ui_lang": shown, "source": "tab"}

    monkeypatch.setattr(mcp_guide, "_strict_session_key", lambda: ("dashboard-chat", ""))
    monkeypatch.setattr(mcp_guide, "_post", post)
    monkeypatch.setattr(mcp_guide, "_get", get)
    return asked


@pytest.mark.parametrize("locations", [50, 200, 800])
def test_find_ui_on_an_english_dashboard_scores_each_location_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locations: int
) -> None:
    _no_auto_tier(tmp_path, monkeypatch)
    monkeypatch.setattr(ui_index, "INDEX_PATH", _index(tmp_path, locations))
    _dashboard_shows(monkeypatch, "en")
    scores: list[int] = []
    real_score = ui_index._score

    def _counting(*args: Any, **kwargs: Any) -> Any:
        scores.append(1)
        return real_score(*args, **kwargs)

    monkeypatch.setattr(ui_index, "_score", _counting)
    answer = json.loads(mcp_guide._call_tool_inner("find_ui", {"query": "widget"}))
    assert answer["status"] == "ok" and answer["locale_source"] == "dashboard"
    assert len(answer["results"]) == ui_index.MAX_RESULTS
    assert len(scores) <= locations, (
        f"{len(scores)} label scores for one find_ui call over {locations} locations "
        "on an English dashboard; the second search reads and labels in the same "
        "locales as the first, so one score per location answers it"
    )


@pytest.mark.parametrize(("shown", "searches"), [("en", 1), ("de", 2)])
def test_only_a_dashboard_in_another_language_searches_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: str, searches: int
) -> None:
    _no_auto_tier(tmp_path, monkeypatch)
    asked = _dashboard_shows(monkeypatch, shown)
    made: list[str | None] = []
    real_find = ui_index.find_ui

    def counting_find(*args: Any, **kwargs: Any) -> dict[str, Any]:
        made.append(kwargs.get("label_lang"))
        return real_find(*args, **kwargs)

    expected = real_find("older sessions", "en", label_lang=shown)
    monkeypatch.setattr(ui_index, "find_ui", counting_find)
    out = json.loads(
        mcp_guide._call_tool_inner("find_ui", {"query": "older sessions", "lang": "en"})
    )
    assert len(made) == searches
    assert len(asked) == 1
    assert out["locale_source"] == "dashboard" and out["resolved_locale"] == shown
    assert [r["label"] for r in out["results"]] == [r["label"] for r in expected["results"]]


@pytest.mark.parametrize("query", ["older sessions", "较早的会话", "voice model", "run now", ""])
@pytest.mark.parametrize(
    ("lang", "shown", "reused"),
    [
        # The dashboard reads the question and writes the labels as before.
        (None, "en", True),
        ("en", "en", True),
        ("xx", "en", True),
        ("fr", "fr", True),
        ("zh-CN", "zh-CN", True),
        # An unshipped dashboard language leaves the question's locales.
        ("fr", "xx", True),
        # The labels change language: only a new search can say.
        (None, "zh-CN", False),
        ("ja", "de", False),
    ],
)
def test_a_relabelled_answer_is_the_answer_a_second_search_gives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    lang: str | None,
    shown: str,
    reused: bool,
) -> None:
    _no_auto_tier(tmp_path, monkeypatch)
    again = ui_index.relabel(ui_index.find_ui(query, lang), lang, shown)
    assert (again is not None) == reused
    if again is not None:
        assert again == ui_index.find_ui(query, lang, label_lang=shown)


def test_the_dashboard_locale_fields_are_never_shorter_than_the_first_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What lets relabel keep an answer the size cap cut: the same records fit."""
    _no_auto_tier(tmp_path, monkeypatch)
    idx = ui_index.load_index()
    tags: list[str | None] = [None, "xx", *idx.labels]
    compared = 0
    for lang in tags:
        q, loc, before = ui_index._locale_meta(idx, lang, None)
        for shown in tags[1:]:
            q2, loc2, after = ui_index._locale_meta(idx, lang, shown)
            if (q, loc) == (q2, loc2):
                assert set(before) <= set(after), (lang, shown)
                assert ui_index._size(after) >= ui_index._size(before), (lang, shown)
                compared += 1
    assert compared, "no language pair keeps the first search's locales"


def test_an_answer_that_no_longer_fits_the_cap_is_searched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_auto_tier(tmp_path, monkeypatch)
    first = ui_index.find_ui("older sessions", "fr")
    assert first["status"] == "ok" and "prose_note" in first
    monkeypatch.setattr(ui_index, "MAX_RESPONSE_BYTES", ui_index._size(first))
    assert ui_index.relabel(first, "fr", "fr") is None
