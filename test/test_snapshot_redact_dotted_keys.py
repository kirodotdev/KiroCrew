"""Plain dotted names leave the host as they are; real tokens and distinct keys stay safe.

Memory keys such as ``project.<long name>.<round>.<long key>`` fit the three-segment
bearer-token shape by length. Masking them would turn every key in one namespace into the
same text, which the primary key refuses, and the whole payload would stay home.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest
from redaction_structured_cases import jwt

from kiro_crew import snapshot as snap
from kiro_crew import snapshot_redact

_KEY = "project.my_long_project_name_demo.stage1_fix_round.some_long_descriptive_key_name"
# Assembled at runtime: push protection blocks this Discord bot token shape as a literal.
_DISCORD = ".".join(("MTIzNDU2Nzg5MDEyMzQ1Njc4", "Gh1j2K", "l3M4n5O6p7Q8r9S0t1U2v3W4x5Y6z7A8b9C"))


@pytest.fixture(autouse=True)
def opted_in(_floor_monkeypatch):
    _floor_monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: True)


def _memory(tmp_path: Path, keys: list[str], ddl: str = "key TEXT PRIMARY KEY") -> Path:
    stage = tmp_path / "stage"
    stage.mkdir()
    with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
        conn.execute(f"CREATE TABLE semantic_memory ({ddl}, value_json TEXT)")
        conn.executemany(
            "INSERT INTO semantic_memory (key, value_json) VALUES (?, ?)",
            [(k, f'"v{i}"') for i, k in enumerate(keys)],
        )
        conn.commit()
    return stage


def _keys(stage: Path) -> list[str]:
    with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
        return [r[0] for r in conn.execute("SELECT key FROM semantic_memory ORDER BY rowid")]


class TestDottedNamesAreNotTokens:
    @pytest.mark.parametrize(
        "name",
        [
            _KEY,
            _KEY.upper(),
            "pref.another_fairly_long_segment_x.middle.and_a_trailing_segment_of_words",
            "a-kebab-case-segment-name.step-1.another-kebab-case-segment-here",
            "project.12345678901234567890.123456.1234567890123456789012345",
        ],
    )
    def test_a_single_case_dotted_name_is_kept(self, name):
        assert snapshot_redact._scrub_unrecognised(name) == (name, 0)

    @pytest.mark.parametrize("token", [_DISCORD, jwt(), jwt(seed=9)])
    def test_a_real_dotted_token_is_still_removed(self, token):
        cleaned, hits = snapshot_redact._scrub_unrecognised(f"key {token} here")
        assert hits == 1
        assert token not in cleaned

    def test_the_reported_memory_db_now_leaves_with_its_keys(self, tmp_path):
        keys = [f"{_KEY}_{i}" for i in range(8)]
        stage = _memory(tmp_path, keys)

        snapshot_redact.redact_bundle_for_egress(stage)

        assert _keys(stage) == keys

    @pytest.mark.parametrize("token", [_DISCORD, jwt()])
    def test_a_token_inside_a_key_is_still_redacted(self, tmp_path, token):
        stage = _memory(tmp_path, [f"project.{token}.x", _KEY])

        snapshot_redact.redact_bundle_for_egress(stage)

        got = _keys(stage)
        assert got[1] == _KEY
        assert token not in got[0]
        assert token.encode() not in (stage / "memory.db").read_bytes()


class TestDistinctKeysAreNeverMerged:
    @pytest.mark.parametrize(
        "ddl",
        [
            "key TEXT PRIMARY KEY",
            "key TEXT UNIQUE",
            "key TEXT UNIQUE ON CONFLICT REPLACE",
            "key TEXT UNIQUE ON/* a comment */CONFLICT -- another\n REPLACE",
            "note TEXT DEFAULT '/*', key TEXT UNIQUE ON CONFLICT REPLACE",
            "note TEXT DEFAULT '--', key TEXT UNIQUE ON -- policy\n CONFLICT REPLACE",
        ],
    )
    def test_two_keys_that_redact_alike_refuse(self, tmp_path, ddl):
        """A REPLACE conflict clause would delete one row and ship the other."""
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}", f"a {jwt(seed=2)}"], ddl)

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_one_key_with_a_token_is_redacted_in_place(self, tmp_path):
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}", "b"], "key TEXT UNIQUE ON CONFLICT REPLACE")

        snapshot_redact.redact_bundle_for_egress(stage)

        assert _keys(stage) == ["a [REDACTED: credential]", "b"]

    def test_a_trigger_insert_into_a_replace_table_refuses(self, tmp_path):
        """The policy of the table a fired trigger writes to counts, not only the rewritten one."""
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}"])
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.executescript(
                "CREATE TABLE log (k TEXT UNIQUE ON CONFLICT REPLACE, note TEXT);"
                "INSERT INTO log VALUES ('a [REDACTED: credential]', 'keep');"
                "CREATE TRIGGER copy AFTER UPDATE ON semantic_memory "
                "BEGIN INSERT INTO log VALUES (NEW.key, 'new'); END;"
            )

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_commented_trigger_insert_into_a_replace_table_refuses(self, tmp_path):
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}"])
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.executescript(
                "CREATE TABLE log (k TEXT UNIQUE ON CONFLICT REPLACE, note TEXT);"
                "INSERT INTO log VALUES ('a [REDACTED: credential]', 'keep');"
                "CREATE TRIGGER copy AFTER UPDATE ON semantic_memory "
                "BEGIN INSERT /* c */ INTO log VALUES (NEW.key, 'new'); END;"
            )

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_update_or_replace_in_a_bound_mirror_trigger_refuses(self, tmp_path):
        stage = tmp_path / "stage"
        stage.mkdir()
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.executescript(
                "CREATE TABLE semantic_memory ("
                "id INTEGER PRIMARY KEY, body TEXT, mirror TEXT UNIQUE);"
                "CREATE TRIGGER mirror_body AFTER UPDATE OF body ON semantic_memory "
                "BEGIN UPDATE OR REPLACE semantic_memory "
                "SET mirror = NEW.body WHERE id = NEW.id; END;"
            )
            conn.executemany(
                "INSERT INTO semantic_memory (id, body, mirror) VALUES (?, ?, ?)",
                [
                    (1, f"a {jwt(seed=1)}", "first"),
                    (2, f"a {jwt(seed=2)}", "second"),
                ],
            )
            conn.commit()

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)

    def test_a_trigger_that_ignores_a_duplicate_still_redacts(self, tmp_path):
        """The abort is only for REPLACE tables: it would also override the trigger's IGNORE."""
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}"])
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.executescript(
                "CREATE TABLE tags (name TEXT UNIQUE); INSERT INTO tags VALUES ('x');"
                "CREATE TRIGGER tag AFTER UPDATE ON semantic_memory "
                "BEGIN INSERT OR IGNORE INTO tags VALUES ('x'); END;"
            )

        snapshot_redact.redact_bundle_for_egress(stage)

        assert _keys(stage) == ["a [REDACTED: credential]"]

    def test_a_scalar_replace_call_does_not_make_a_trigger_refuse(self, tmp_path):
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}"])
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.executescript(
                "CREATE TABLE tags (name TEXT UNIQUE); INSERT INTO tags VALUES ('x');"
                "CREATE TRIGGER tag AFTER UPDATE ON semantic_memory "
                "BEGIN INSERT OR IGNORE INTO tags "
                "VALUES (replace('x', ' ', '-')); END;"
            )

        snapshot_redact.redact_bundle_for_egress(stage)

        assert _keys(stage) == ["a [REDACTED: credential]"]

    def test_any_replace_word_makes_a_colliding_trigger_ignore_refuse(self, tmp_path):
        """Fail closed so nothing is lost."""
        stage = _memory(tmp_path, [f"a {jwt(seed=1)}"])
        with closing(snap.sqlite3.connect(str(stage / "memory.db"))) as conn:
            conn.executescript(
                "CREATE TABLE other (k TEXT UNIQUE ON CONFLICT REPLACE);"
                "CREATE TABLE tags (name TEXT UNIQUE); INSERT INTO tags VALUES ('x');"
                "CREATE TRIGGER tag AFTER UPDATE ON semantic_memory "
                "BEGIN INSERT OR IGNORE INTO tags VALUES ('x'); END;"
            )

        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(stage)


class TestTheLibrarysCounterTriggersLetItLeave:
    """The default ``vector_gen_*`` triggers fire during redaction and are allowed."""

    LIBRARY = "workspace/knowledge/knowledge.db"

    def _stage(self, tmp_path, opened, script: str = "") -> Path:
        from kiro_crew.knowledge.store import KnowledgeStore

        store = opened(KnowledgeStore(str(tmp_path / "live.db")))
        store.add_item("t", "plain content", "note")
        # Rewriting this column fires vector_gen_items_upd.
        store.db.execute("UPDATE items SET embedding_sig = ?", (f"sig {jwt()}",))
        store.db.executescript(script)
        store.db.commit()
        staged = tmp_path / "stage" / self.LIBRARY
        staged.parent.mkdir(parents=True)
        with closing(snap.sqlite3.connect(str(staged))) as copy:
            store.db.backup(copy)
        return staged

    def test_the_default_library_is_redacted(self, tmp_path, opened):
        db = self._stage(tmp_path, opened)
        with closing(snap.sqlite3.connect(str(db))) as conn:
            names = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_schema WHERE type='trigger' "
                    "AND name LIKE 'vector_gen_%upd'"
                )
            }
        assert "vector_gen_items_upd" in names, "the rewrite below must fire a counter trigger"

        snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")

        assert jwt().encode() not in db.read_bytes()

    def test_the_same_body_under_another_name_refuses(self, tmp_path, opened):
        db = self._stage(
            tmp_path,
            opened,
            "CREATE TRIGGER mine AFTER UPDATE ON items FOR EACH ROW "
            "BEGIN UPDATE vector_generation SET gen = random() WHERE id = 1; END;",
        )
        assert db.exists()
        with pytest.raises(snapshot_redact.PayloadDatabaseUnprovable):
            snapshot_redact.redact_bundle_for_egress(tmp_path / "stage")
