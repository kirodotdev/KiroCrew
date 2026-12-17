"""The find_ui index keeps its searchable forms small: no ``__dict__``, shared parts.

The parsed index lives for the whole guide server, about 12,000 forms, so each
``_Text`` has slots, and equal tokens, token tuples and content sets across the index
are one object (``_Text.of(..., shared=...)``).
"""

from __future__ import annotations

from kiro_crew import ui_index_load
from kiro_crew.ui_index_match import _Text


def test_the_index_forms_keep_no_dict_and_share_equal_parts() -> None:
    # The committed index alone: a built dashboard's auto tier is parsed with its own map.
    idx = ui_index_load.load_index(path=ui_index_load.INDEX_PATH)
    forms = [t for per in idx.texts.values() for ts in per.values() for t in ts]
    assert forms and not any(hasattr(t, "__dict__") for t in forms)
    seen: dict[object, object] = {}
    for t in forms:
        assert seen.setdefault(t.tokens, t.tokens) is t.tokens
        assert seen.setdefault(t.content, t.content) is t.content
        for token in (*t.tokens, *t.content):
            assert seen.setdefault(token, token) is token


def test_a_form_made_without_a_shared_map_is_the_same_form() -> None:
    shared: dict[object, object] = {}
    for raw in ("Open the settings", "設定を開く", "Stop generation"):
        assert _Text.of(raw, shared=shared) == _Text.of(raw)
