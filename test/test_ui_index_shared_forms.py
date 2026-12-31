"""The find_ui index keeps its searchable forms small: no ``__dict__``, shared parts.

The parsed index lives for the whole guide server, about 12,000 forms, so each
``_Text`` has slots; equal tokens, token tuples, content tuples and whole forms across
the index are one object (``_Text.of(..., shared=...)``); an index form keeps its content
words as a sorted tuple rather than a frozenset; and a location's forms per locale are a
tuple. A question's form keeps a frozenset. The matcher reads both through
``frozenset()``, so the replies are the ones the frozenset forms gave.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from kiro_crew import ui_index, ui_index_load
from kiro_crew.ui_index_match import _Index, _Text


def test_the_index_forms_keep_no_dict_and_share_equal_parts() -> None:
    # The committed index alone: a built dashboard's auto tier is parsed with its own map.
    idx = ui_index_load.load_index(path=ui_index_load.INDEX_PATH)
    forms = [t for per in idx.texts.values() for ts in per.values() for t in ts]
    assert forms and not any(hasattr(t, "__dict__") for t in forms)
    seen: dict[object, object] = {}
    for t in forms:
        assert seen.setdefault(t, t) is t
        assert seen.setdefault(t.tokens, t.tokens) is t.tokens
        assert seen.setdefault(t.content, t.content) is t.content
        for token in (*t.tokens, *t.content):
            assert seen.setdefault(token, token) is token


def test_an_index_form_keeps_its_content_words_as_a_sorted_tuple() -> None:
    idx = ui_index_load.load_index(path=ui_index_load.INDEX_PATH)
    for per in idx.texts.values():
        for ts in per.values():
            assert type(ts) is tuple
            for t in ts:
                assert type(t.content) is tuple
                assert list(t.content) == sorted(set(t.content))


def test_a_form_made_with_a_shared_map_differs_only_in_how_it_holds_its_content() -> None:
    shared: dict[object, object] = {}
    for raw in ("Open the settings", "設定を開く", "Stop generation", "stop the stop button"):
        indexed, asked = _Text.of(raw, shared=shared), _Text.of(raw)
        assert type(asked.content) is frozenset
        assert frozenset(indexed.content) == asked.content
        assert dataclasses.replace(indexed, content=frozenset(indexed.content)) == asked


def _queries(idx: _Index) -> list[tuple[str, dict[str, str]]]:
    free = [
        "where are MCP servers",
        "model settings",
        "stop button",
        "how do I change the theme",
        "voice model",
        "search everything",
        "import an artifact",
        "chat about dinner",
        "模型设置",
        "停止按钮",
        "テーマを変更",
        "Einstellungen",
        "turn on computer use",
    ]
    labels = []
    for loc in list(idx.by_id.values())[::30]:
        for code in ("en", *[c for c in idx.labels if c != "en"][::6]):
            text = idx.labels.get(code, {}).get(loc["label_key"])
            if text:
                labels.append(text)
    asked = [(q, {}) for q in free + labels]
    return (
        asked
        + [(q, {"lang": "de"}) for q in free[:4]]
        + [(q, {"label_lang": "ja"}) for q in free[:4]]
    )


def test_find_ui_replies_as_it_did_with_frozenset_forms(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path, auto_path = ui_index_load.INDEX_PATH, tmp_path / "no-auto-tier.json"
    idx = ui_index_load.load_index(path, auto_path)
    asked = _queries(idx)
    assert len(asked) > 60

    def replies() -> list[dict[str, object]]:
        return [
            ui_index.find_ui(
                q, kw.get("lang"), label_lang=kw.get("label_lang"), path=path, auto_path=auto_path
            )
            for q, kw in asked
        ]

    compact = replies()
    assert sum(1 for r in compact if r.get("results")) > len(asked) // 2

    # The same index with every form as it was built before: content a frozenset,
    # each locale's forms a list, no form shared. The ancestor contexts are rebuilt.
    def as_before(t: _Text) -> _Text:
        return dataclasses.replace(t, content=frozenset(t.content))

    before = {
        loc_id: {code: [as_before(t) for t in ts] for code, ts in per.items()}
        for loc_id, per in idx.texts.items()
    }
    monkeypatch.setattr(idx, "texts", before)
    monkeypatch.setattr(idx, "contexts", {})
    assert ui_index_load.load_index(path, auto_path) is idx
    assert replies() == compact
