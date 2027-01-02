"""``SkillSearchIndex.store_metadata`` writes a whole listing with a fixed number of statements.

The statements are counted here, and the two tables are compared with what one statement per
row and per word would have written.
"""

from __future__ import annotations

import json
import random
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from kiro_crew.memory_recall import recall_terms
from kiro_crew.skill_search_index import SkillSearchIndex

#: Words of every kind the tokenizer and a JSON argument can meet.
_WORDS = (
    "deploy deployment PROJ-123 hooks.py re_read café Straße ΛΌΓΟΣ 部署流程 かな한글 हिन्दी "
    'say"so" back\\slash tab\tbed new\nline nul\x00byte 🚀 \u2028line [x] {"a":1} $[0] it\'s ; --'
).split(" ")

Row = tuple[str, str, dict]


def _rows(rng: random.Random, count: int, paths: int) -> list[Row]:
    """*count* rows over at most *paths* paths, so that some paths come twice."""
    made: list[Row] = []
    for n in range(count):
        meta = {
            field: " ".join(rng.choices(_WORDS, k=rng.randint(0, 9)))
            for field in ("_catalog_key", "name", "description", "triggers")
            if rng.random() < 0.9
        }
        made.append((f"/skills/a 'b' é/{rng.randrange(paths)}/SKILL.md", f"1:2:{n}:4:5", meta))
    return made


def _row_by_row(db: sqlite3.Connection, rows: list[Row]) -> None:
    """The same write with one statement for each row and each word, in order."""
    for path, fingerprint, meta in rows:
        db.execute(
            "INSERT OR REPLACE INTO skill_metadata(path, fingerprint, metadata) VALUES (?, ?, ?)",
            (path, fingerprint, json.dumps(meta, ensure_ascii=False)),
        )
        db.execute("DELETE FROM skill_meta_term WHERE path = ?", (path,))
        said = " ".join(meta.get(field, "") for field in ("_catalog_key", "name", "description"))
        for term in recall_terms(said.lower()):
            db.execute(
                "INSERT OR IGNORE INTO skill_meta_term(term, path) VALUES (?, ?)", (term, path)
            )
    db.commit()


def _tables(path: Path) -> tuple[list, list]:
    with closing(sqlite3.connect(path)) as db:
        return (
            db.execute(
                "SELECT path, fingerprint, metadata FROM skill_metadata ORDER BY 1"
            ).fetchall(),
            db.execute("SELECT term, path FROM skill_meta_term ORDER BY 1, 2").fetchall(),
        )


@pytest.mark.parametrize("seed", range(6))
def test_the_tables_hold_what_one_statement_per_row_writes(tmp_path, opened, seed):
    rng = random.Random(seed)
    index = opened(SkillSearchIndex(tmp_path / "set.sqlite3"))
    by_row = opened(SkillSearchIndex(tmp_path / "rows.sqlite3"))
    # Three listings on one file: later ones replace rows and take words away again.
    for _ in range(3):
        rows = _rows(rng, count=40, paths=25)
        assert index.store_metadata(rows) is True
        _row_by_row(by_row._db(), rows)
        assert _tables(tmp_path / "set.sqlite3") == _tables(tmp_path / "rows.sqlite3")
    metadata, words = _tables(tmp_path / "set.sqlite3")
    assert len(metadata) > 15 and len(words) > 100, "the generated rows say nothing"


def _statements(index: SkillSearchIndex, rows: list[Row]) -> list[str]:
    made: list[str] = []
    db = index._db()
    db.set_trace_callback(made.append)
    try:
        assert index.store_metadata(rows) is True
    finally:
        db.set_trace_callback(None)
    return made


def test_the_number_of_statements_does_not_follow_the_number_of_skills(tmp_path, opened):
    index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
    rng = random.Random(7)
    few = _statements(index, _rows(rng, count=3, paths=1_000_000))
    many = _statements(index, _rows(rng, count=400, paths=1_000_000))
    assert len(few) == len(many), f"{len(few)} statements for 3 rows, {len(many)} for 400"
    assert _statements(index, []) == []


def test_a_failed_write_changes_nothing_and_says_so(tmp_path, opened):
    index = opened(SkillSearchIndex(tmp_path / "index.sqlite3"))
    first = [("/a/SKILL.md", "1:1:1:1:1", {"name": "alpha"})]
    assert index.store_metadata(first) is True
    before = _tables(tmp_path / "index.sqlite3")
    index._db().execute(
        "CREATE TRIGGER no_words BEFORE INSERT ON skill_meta_term "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )
    index._db().commit()

    assert index.store_metadata([("/a/SKILL.md", "2:2:2:2:2", {"name": "beta"})]) is False

    assert _tables(tmp_path / "index.sqlite3") == before
    assert index.metadata_snapshot() == {"/a/SKILL.md": ("1:1:1:1:1", {"name": "alpha"})}
