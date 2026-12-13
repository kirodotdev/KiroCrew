"""``import_memory`` keeps an episodic row whose ``importance`` is not a number.

An export file is the user's own data, so a bad importance never costs a row its
import: a value ``float()`` reads is kept as before (the store bounds it to
``0..1`` on write), and any other value takes the default importance.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

import pytest
from vector_memory_coverage_helpers import _DIM

from kiro_crew.vector_memory import VectorMemoryStore

_TEXT = "The deploy window for the tokyo cluster is every tuesday morning."
# The importance import_memory stores for an entry without a usable one, as on main.
_DEFAULT = 0.5


def _imported_importance(tmp_path: Path, entry: dict) -> tuple[dict[str, int], float | None]:
    store = VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=_DIM)
    store.init()
    counts = store.import_memory({"episodic": [{"text": _TEXT, **entry}]})
    rows = store._fetch_all_locked("SELECT importance FROM episodic_memories WHERE is_deleted = 0")
    store.close()
    return counts, (float(rows[0]["importance"]) if rows else None)


_BAD = "unreadable_importance_still_imports_the_row"
_KEPT = "a_value_main_imported_keeps_its_importance"


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("high", id=f"{_BAD}-str-high"),
        pytest.param("", id=f"{_BAD}-empty-str"),
        pytest.param(None, id=f"{_BAD}-None"),
        pytest.param([0.9], id=f"{_BAD}-list"),
        pytest.param({"v": 0.9}, id=f"{_BAD}-dict"),
        pytest.param(10**400, id=f"{_BAD}-400-digit-int"),
    ],
)
def test_an_unreadable_importance_imports_the_row_at_the_default(
    tmp_path: Path, raw: object
) -> None:
    counts, importance = _imported_importance(tmp_path, {"importance": raw})
    assert counts == {"semantic": 0, "episodic": 1, "skipped": 0}
    assert importance == _DEFAULT


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        pytest.param(0.7, 0.7, id=f"{_KEPT}-0.7"),
        pytest.param("0.7", 0.7, id=f"{_KEPT}-str-0.7"),
        pytest.param(7, 1.0, id=f"{_KEPT}-7"),
        pytest.param(-3, 0.0, id=f"{_KEPT}--3"),
        pytest.param(True, 1.0, id=f"{_KEPT}-True"),
        pytest.param(math.inf, 1.0, id=f"{_KEPT}-inf"),
        pytest.param(float("nan"), 1.0, id=f"{_KEPT}-nan"),
        pytest.param("nan", 1.0, id=f"{_KEPT}-str-nan"),
    ],
)
def test_a_readable_importance_is_stored_as_before(
    tmp_path: Path, raw: object, stored: float
) -> None:
    counts, importance = _imported_importance(tmp_path, {"importance": raw})
    assert counts == {"semantic": 0, "episodic": 1, "skipped": 0}
    assert importance == stored


def test_a_missing_importance_takes_the_default(tmp_path: Path) -> None:
    counts, importance = _imported_importance(tmp_path, {})
    assert counts == {"semantic": 0, "episodic": 1, "skipped": 0}
    assert importance == _DEFAULT


@pytest.mark.parametrize("raw", ["high", None, [0.9]])
def test_a_replaced_importance_logs_one_warning_without_the_value(
    tmp_path: Path, raw: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        _imported_importance(tmp_path, {"importance": raw})
    warnings = [
        r.getMessage() for r in caplog.records if "memory import: importance" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "high" not in warnings[0]


def test_a_readable_importance_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="kiro_crew.vector_memory"):
        _imported_importance(tmp_path, {"importance": 0.7})
    assert not [r for r in caplog.records if "memory import: importance" in r.getMessage()]


def test_a_bad_importance_does_not_cost_the_rows_after_it(tmp_path: Path) -> None:
    store = VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=_DIM)
    store.init()
    counts = store.import_memory(
        {
            "episodic": [
                {"text": _TEXT, "importance": "high"},
                {"text": "A second distinct episode about the paris database failover drill."},
            ]
        }
    )
    assert counts == {"semantic": 0, "episodic": 2, "skipped": 0}
    store.close()
