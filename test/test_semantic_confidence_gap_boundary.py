"""An automated V1 fact write a full tenth less confident keeps the stored fact.

The V1 conflict rule (memory-skills-hooks.md, "V1 conflict resolution"): the newer
value wins only when the confidence difference is LESS than 0.1, whichever side of
0.1 the pair's raw float difference lands on (``0.9 - 0.8`` is just under it).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.vector_memory import SemanticRejectCode, VectorMemoryStore

# Every pair is a gap of exactly 0.1 on the decimal scale the writers use
# (consolidation's model confidences, the owner provider's 0.9, migration's 0.85).
EXACT_GAPS = [(1.0, 0.9), (0.95, 0.85), (0.9, 0.8), (0.8, 0.7), (0.7, 0.6), (0.4, 0.3)]

# (stored, incoming, newer value wins): gaps under a tenth and equal or higher
# writes land; gaps over a tenth refuse.
AROUND_THE_GAP = [
    (0.9, 0.85, True),
    (0.95, 0.9, True),
    (0.85, 0.8, True),
    (1.0, 0.9000000001, True),
    (0.8, 0.8, True),
    (0.8, 0.9, True),
    (0.7, 1.0, True),
    (0.95, 0.8, False),
    (1.0, 0.8999999999, False),
]


def _stored(tmp_path: Path, opened, stored: float) -> VectorMemoryStore:
    # Threshold 0 so the lower pairs reach the conflict rule instead of the
    # confidence gate; the rule under test does not read the threshold.
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", confidence_threshold=0.0))
    store.init()
    assert store.set_semantic("project.db", "postgres", stored, "consolidation:a") is None
    return store


@pytest.mark.parametrize(("stored", "incoming"), EXACT_GAPS)
def test_a_write_a_full_tenth_less_confident_keeps_the_stored_fact(
    tmp_path: Path, opened, stored: float, incoming: float
) -> None:
    store = _stored(tmp_path, opened, stored)

    reply = store.set_semantic("project.db", "mysql", incoming, "consolidation:b")

    kept = store.get_semantic("project.db")["value_json"]
    assert kept == '"postgres"' and reply is not None, (
        f"stored at {stored}, an automated write at {incoming} (a gap of 0.1, not less) "
        f"replaced the fact with {kept} and was answered {reply!r}; "
        "the spec keeps the higher-confidence value"
    )
    assert reply[0] == SemanticRejectCode.CONFLICT
    assert f"({stored:.2f} vs {incoming:.2f})" in reply[1]


@pytest.mark.parametrize(("stored", "incoming", "wins"), AROUND_THE_GAP)
def test_only_a_gap_of_a_tenth_or_more_refuses(
    tmp_path: Path, opened, stored: float, incoming: float, wins: bool
) -> None:
    store = _stored(tmp_path, opened, stored)
    reply = store.set_semantic("project.db", "mysql", incoming, "consolidation:b")
    if wins:
        assert reply is None
    else:
        assert reply is not None and reply[0] == SemanticRejectCode.CONFLICT
    assert store.get_semantic("project.db")["value_json"] == ('"mysql"' if wins else '"postgres"')
