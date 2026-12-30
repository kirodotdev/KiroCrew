"""The find_ui index builds its ~13,000 forms through fast paths that give the same forms.

``_Text.of`` runs for every label, alias and search term in every shipped locale when the
guide server first parses the index, which was most of a chat's first ``find_ui``. Its
helpers now take shortcuts: :func:`normalize` keeps or blanks each character through a
per-character table, the CJK test is one regex over the string, and :func:`_strip_cjk`
skips the phrase loop when no stop phrase occurs (and ``_Text.of`` skips it for a form with
no CJK character, which holds only while every stop phrase is CJK). These checks pin each
shortcut to the rule it replaced.
"""

from __future__ import annotations

import json
import unicodedata

import pytest

from kiro_crew import ui_index_load, ui_index_match
from kiro_crew.ui_index_match import (
    _ALL_WORDS,
    _CJK_CHAR_RE,
    _CJK_STOP_PHRASES,
    _SPACE_RE,
    _is_cjk,
    _stem,
    _strip_cjk,
    _Text,
    normalize,
)

_TRICKY = (
    "Ａｂｃ İstanbul ǅ ß ﬁ ½ ①\u0301 e\u0301 \u200b\u00a0\t_-/·・ー々〆 한글 ㄱ ᄀ 日本語 ｶﾀｶﾅ 𝐀 😀"
)


def _old_is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        0x3040 <= o <= 0x30FF
        or 0x3400 <= o <= 0x4DBF
        or 0x4E00 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0xAC00 <= o <= 0xD7AF
        or 0x1100 <= o <= 0x11FF
        or 0x3130 <= o <= 0x318F
    )


def _old_normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold().replace("i\u0307", "i")
    kept = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in folded)
    return _SPACE_RE.sub(" ", kept).strip()


def _old_strip_cjk(compact: str) -> str:
    for phrase in _CJK_STOP_PHRASES:
        compact = compact.replace(phrase, "")
    return compact


def _old_stem(token: str) -> str:
    if _ALL_WORDS.match(token):
        return "every"
    if token.isascii() and len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _index_texts() -> list[str]:
    raw = json.loads(ui_index_load.INDEX_PATH.read_text(encoding="utf-8"))
    texts = [v for table in raw["labels"].values() for v in table.values()]
    texts += [t for loc in raw["locations"] for ts in (loc.get("terms") or {}).values() for t in ts]
    return [*texts, *_TRICKY.split(" "), _TRICKY, "在哪里设置模型", "어디 있나요 모델"]


def test_every_stop_phrase_is_cjk_only() -> None:
    # _Text.of keeps a non-CJK form's compact text whole on this invariant.
    assert all(phrase and all(_is_cjk(c) for c in phrase) for phrase in _CJK_STOP_PHRASES)


def test_the_cjk_regex_and_is_cjk_accept_the_old_ranges_at_every_edge() -> None:
    edges = [0x3040, 0x30FF, 0x3400, 0x4DBF, 0x4E00, 0x9FFF, 0xF900, 0xFAFF, 0xAC00, 0xD7AF]
    edges += [0x1100, 0x11FF, 0x3130, 0x318F]
    for cp in {e + d for e in edges for d in (-1, 0, 1)} | set(range(0x80)):
        old = _old_is_cjk(chr(cp))
        assert (_CJK_CHAR_RE.search(chr(cp)) is not None) == old, hex(cp)
        assert _is_cjk(chr(cp)) == old, hex(cp)


def test_the_keep_table_stops_growing_at_its_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    table = ui_index_match._KeepLMN()
    monkeypatch.setattr(ui_index_match, "_KEEP_LMN_MAX", 3)
    assert "a,b;c d!".translate(table) == "a b c d "
    assert len(table) == 3


def test_the_fast_paths_give_the_forms_the_plain_rules_gave() -> None:
    for text in _index_texts():
        norm = _old_normalize(text)
        assert normalize(text) == norm, text
        compact = norm.replace(" ", "")
        assert _strip_cjk(compact) == _old_strip_cjk(compact), text
        assert [_stem(t) for t in norm.split(" ")] == [_old_stem(t) for t in norm.split(" ")]
        form = _Text.of(text, "zh-CN")
        assert form.cjk == any(_old_is_cjk(c) for c in compact), text
        assert form.core == _old_strip_cjk(compact), text
