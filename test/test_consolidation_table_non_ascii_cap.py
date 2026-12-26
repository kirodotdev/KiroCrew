"""The consolidation table prices non-ASCII facts by the characters they hold.

``## Current Semantic Memory`` is held under 65,536 characters. Rendered with
``json.dumps``'s default ``ensure_ascii=True``, each non-ASCII character is a six-character
``\\uXXXX`` escape, in the prompt and in the length the cap checks: 300 Chinese facts that
fit as written measure about 134,000 and show fewer than half their rows. The first test
runs a real store and pass under both ``memory.consolidation_selection`` values; the
second drives the two cuts directly.
"""

from __future__ import annotations

import json
import re

import pytest
from test_consolidation_selection_setting import _block_and_visible_keys, _write_selection

from kiro_crew.history_consolidation import (
    _SEMANTIC_OMISSION_NOTICE,
    _SEMANTIC_OMISSION_NOTICE_UNSCORED,
    _bounded_semantic_table,
    _newest_semantic_table,
)
from kiro_crew.vector_memory_constants import _SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION

_CAP = _SEMANTIC_PROMPT_CAP_PER_CONSOLIDATION
_OMISSION = re.compile(r"\[Context budget: omitted (\d+) of (\d+) semantic rows\b")
_ROWS = 300
#: One realistic fact of a Chinese-speaking person's Bot (75 characters).
_FACT = (
    "用户在北京的一家金融科技公司担任后端工程师，主要使用 Go 和 PostgreSQL，"
    "偏好在代码评审中收到简洁、直接的意见，并且每周三下午不安排会议。"
)
_KOREAN = "사용자는 서울의 핀테크 회사에서 백엔드 엔지니어로 일하며 Go를 주로 씁니다."
_RUSSIAN = (
    "Пользователь работает бэкенд-инженером в финтех-компании в Москве, в основном пишет "
    "на Go и PostgreSQL и предпочитает короткие прямые комментарии."
)
_EMOJI = "Prefers 🚀 for ship-it, ✅ for done, 🔥 for urgent, 👀 for looking and 🎉 for a release."
#: ASCII holding what JSON escapes either way: a quote, a backslash, a tab, a line break.
_ASCII = 'Says "ship it" when done, keeps a back\\slash in paths,\ta tab and a\nline break.'
_CUTS = {"newest": _newest_semantic_table, "relevance": _bounded_semantic_table}
_STORES = {
    "mixed": [_FACT, _KOREAN, _RUSSIAN, _EMOJI, _ASCII] * 50,  # fits as written only
    "cyrillic": [_RUSSIAN] * _ROWS,  # over the cap even as written
    "ascii": [_ASCII * 2] * _ROWS,  # over the cap, rendered as the default renders it
}


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["newest", "relevance"])
async def test_a_table_of_chinese_facts_that_fits_the_cap_is_shown_whole(
    tmp_path, opened, selection: str
) -> None:
    from kiro_crew.vector_memory import VectorMemoryStore

    _write_selection(selection)
    store = opened(VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=16))
    store.init()
    store.embed_fn = None
    # A table that fits needs no signal, so relevance reads no rotation cursor.
    cursor_reads: list[None] = []
    store.consolidation_rotation_cursor = lambda: cursor_reads.append(None)
    for index in range(_ROWS):
        value = f"{_FACT}（{index}）"
        assert store.set_semantic(f"user.fact_{index:03d}", value, 0.9, "user_explicit") is None
    stored = store.get_all_semantic()
    assert len(stored) == _ROWS
    # As written, as every sibling block renders it, the table is well under the cap.
    table = [{k: row[k] for k in ("key", "value_json", "confidence")} for row in stored]
    assert len(json.dumps(table, indent=1, ensure_ascii=False)) < 50_000 < _CAP

    block, visible = await _block_and_visible_keys(store)

    omitted = _OMISSION.search(block)
    # The model is shown every row, and no notice tells it some keys are missing.
    assert len(visible) == _ROWS, f"{_ROWS - len(visible)} of {_ROWS} rows left out" + (
        f"; notice says omitted {omitted.group(1)}" if omitted else ""
    )
    assert omitted is None
    assert cursor_reads == []
    # It reads the facts in their own characters, not as \uXXXX escapes.
    assert block.count("北京") == _ROWS
    assert "\\u" not in block


def _rows_and_entries(facts: list[str]) -> tuple[list[dict], list[dict]]:
    """A row and entry per fact, each newer than the last, then a newest row whose stored
    ``value_json`` holds escape text. Fixed-width suffixes keep a fact's rows one price."""
    rows, entries = [], []
    for index, fact in enumerate(facts):
        key = f"user.fact_{index:03d}"
        stamp = f"2026-11-01T10:{index // 60:02d}:{index % 60:02d}+00:00"
        rows.append({"key": key, "updated_at": stamp})
        value_json = json.dumps(f"{fact} ({index:03d})", ensure_ascii=False)
        entries.append({"key": key, "value_json": value_json, "confidence": 0.9})
    rows.append({"key": "user.escaped", "updated_at": "2026-12-01T10:00:00+00:00"})
    entries.append({"key": "user.escaped", "value_json": json.dumps("中文"), "confidence": 0.9})
    return rows, entries


def _table(block: str) -> str:
    """The block's JSON table, without the notice line an over-cap block ends with."""
    head, _, last = block.rpartition("\n")
    return head if last.startswith("[Context budget:") else block


@pytest.mark.parametrize("cut", sorted(_CUTS))
@pytest.mark.parametrize("store", sorted(_STORES))
def test_a_cut_shows_rows_as_written_and_keeps_every_row_that_fits(store: str, cut: str) -> None:
    rows, entries = _rows_and_entries(_STORES[store])
    result = _CUTS[cut](rows, entries, _CAP)

    shown = [entry for entry in entries if entry["key"] in result.visible_keys]
    table = _table(result.text)
    assert table == json.dumps(shown, indent=1, ensure_ascii=False)
    # The stored escape text is kept as stored, not decoded.
    assert json.dumps(json.dumps("中文")) in table
    if store == "ascii":
        assert table == json.dumps(shown, indent=1)
    whole = json.dumps(entries, indent=1, ensure_ascii=False)
    if len(whole) <= _CAP:
        assert len(json.dumps(entries, indent=1)) > _CAP
        assert (result.text, result.omitted) == (whole, 0)
        return
    # The newest cut's rows fit the cap; the relevance cut also keeps room for the
    # wider of its two notices. Either way no row left out fits beside the shown ones.
    widest = max(
        len(notice.format(count=len(rows), total=len(rows), limit=_CAP))
        for notice in (_SEMANTIC_OMISSION_NOTICE, _SEMANTIC_OMISSION_NOTICE_UNSCORED)
    )
    limit = _CAP if cut == "newest" else _CAP - 1 - widest
    assert len(table) <= limit
    left_out = [entry for entry in entries if entry["key"] not in result.visible_keys]
    assert result.omitted == len(left_out) > 0
    for entry in left_out:
        assert len(json.dumps([*shown, entry], indent=1, ensure_ascii=False)) > limit
