"""A semantic memory key is judged whole: a trailing newline is no part of one.

``_KEY_PATTERN`` ends in ``$``, which also matches just before a final newline,
so every check of it uses ``fullmatch``. Without that, ``user.name`` and
``user.name`` plus a newline were two facts that print the same.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import memory_kind_routing
from kiro_crew.vector_memory import SemanticRejectCode, VectorMemoryStore

NEWLINE = chr(10)


def test_a_key_with_a_trailing_newline_is_refused_and_nothing_is_stored(
    tmp_path: Path, opened
) -> None:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db"))
    store.init()
    assert store.set_semantic("user.name", "Ada", 1.0, "user_explicit") is None
    refused = store.set_semantic("user.name" + NEWLINE, "Eve", 1.0, "user_explicit")
    assert refused is not None and refused[0] == SemanticRejectCode.KEY_FORMAT
    assert store.get_semantic("user.name" + NEWLINE) is None
    entry = store.get_semantic("user.name")
    assert entry is not None and entry["value_json"] == '"Ada"'


def test_a_routed_item_whose_key_ends_in_a_newline_is_not_routed() -> None:
    key = memory_kind_routing.ROUTED_PREFIX + "pref"
    assert memory_kind_routing.is_routed({"key": key, "value": "x"})
    assert not memory_kind_routing.is_routed({"key": key + NEWLINE, "value": "x"})
