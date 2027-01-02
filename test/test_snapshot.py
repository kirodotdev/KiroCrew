"""Tests for kiro_crew.snapshot — snapshot and restore."""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import snapshot_helpers
from snapshot_helpers import unpinnable_argv
from windows_sim import atomic_write_retries_as_on_windows, unlink_sharing_violation

from conftest import requires_o_nofollow, requires_symlinks
from kiro_crew import snapshot as snapshot_mod
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.memory_schema import MEMORY_META_SQL
from kiro_crew.snapshot import restore_main, snapshot_main

# ── Helpers ───────────────────────────────────────────────────────────────────


# The shared autouse fixture, bound here by name so pytest registers it for this module.
_no_gateway = snapshot_helpers._no_gateway


def _setup_fake_kirocrew(d: Path) -> None:
    """Create a realistic fake ~/.kirocrew directory."""
    for sub in (
        "workspace/memory/history",
        "workspace/knowledge",
        "workspace/hygiene_data",
        "skills/my-skill",
        "plan_memory",
    ):
        (d / sub).mkdir(parents=True, exist_ok=True)

    # The markdown half of memory, which the `memory` component claims alongside the
    # databases so restoring memory does not require the whole workspace.
    (d / "workspace/memory/preferences.md").write_text("- prefers terse answers\n")
    (d / "workspace/memory/projects.md").write_text("# Active Projects\n")
    (d / "workspace/knowledge/kb.sqlite3").write_bytes(b"SQLite format 3\x00stub")

    # memory.db with all tables
    conn = sqlite3.connect(str(d / "memory.db"))
    conn.executescript("""
        CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        CREATE TABLE semantic_memory (key TEXT PRIMARY KEY, value_json TEXT NOT NULL,
            confidence REAL DEFAULT 0.5, source TEXT NOT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, is_deleted INTEGER DEFAULT 0, embedding BLOB);
        CREATE TABLE episodic_memories (id TEXT PRIMARY KEY, conversation_id TEXT,
            text TEXT NOT NULL, embedding BLOB, tags TEXT DEFAULT '[]',
            importance REAL DEFAULT 0.5, created_at TEXT NOT NULL,
            last_accessed_at TEXT, is_deleted INTEGER DEFAULT 0);
        CREATE TABLE memory_events (id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL, memory_type TEXT NOT NULL, memory_key TEXT NOT NULL,
            old_value TEXT, new_value TEXT, source TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE knowledge_facts (id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL, predicate TEXT NOT NULL, object TEXT NOT NULL,
            episode_id TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(subject, predicate, object));
        CREATE TABLE knowledge_edges (source_key TEXT NOT NULL, target_key TEXT NOT NULL,
            relation TEXT NOT NULL DEFAULT 'related', weight REAL NOT NULL DEFAULT 0.0,
            metadata TEXT DEFAULT '{}', created_at TEXT NOT NULL,
            PRIMARY KEY (source_key, target_key, relation));
        INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, updated_at)
            VALUES ('test.key1', '"value1"', 0.9, 'test', '2026-01-01', '2026-01-01');
        INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, updated_at)
            VALUES ('test.key2', '"value2"', 0.8, 'test', '2026-01-01', '2026-01-01');
        INSERT INTO episodic_memories (id, text, created_at)
            VALUES ('ep1', 'test episode 1', '2026-01-01');
        INSERT INTO episodic_memories (id, text, created_at)
            VALUES ('ep2', 'test episode 2', '2026-01-01');
        INSERT INTO knowledge_facts (subject, predicate, object, episode_id, created_at)
            VALUES ('user', 'prefers', 'dark_mode', 'ep1', '2026-01-01');
        INSERT INTO knowledge_edges (source_key, target_key, relation, weight, created_at)
            VALUES ('user', 'dark_mode', 'prefers', 1.0, '2026-01-01');
    """)
    conn.close()

    (d / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (d / _CRONS_FILE).write_text(
        json.dumps(
            {
                "version": 2,
                "jobs": [
                    {
                        "id": "abc123",
                        "name": "test-job",
                        "message": "hello",
                        "schedule": {"kind": "cron", "cron_expr": "0 9 * * *"},
                    }
                ],
            }
        )
    )
    (d / "config.json").write_text('{"agent": {"model": "test"}}')
    (d / "session_map.json").write_text("{}")
    (d / "hooks.json").write_text("{}")
    (d / "sel_hmac.key").write_bytes(b"\x00\x01\x02\x03")
    (d / "telemetry_salt").write_bytes(b"\x04" * snapshot_mod._TELEMETRY_SALT_BYTES)
    (d / "notifications.jsonl").write_text('{"ts":"2026-01-01","msg":"test"}\n')
    (d / "project_dir").write_text("/home/user/project")
    (d / "workspace_dir").write_text("/home/user/.kirocrew/workspace")
    (d / "workspace/memory/history/2026-01-01.md").write_text("history entry")
    (d / "workspace/doc.md").write_text("doc content")
    (d / "workspace/hygiene_data/week1.json").write_text("big data")
    (d / "plan_memory/plan1.json").write_text("plan data")
    (d / "skills/my-skill/SKILL.md").write_text("# My Skill")


def _make_snapshot(src: Path, out: Path, extra_args: list[str] | None = None) -> Path:
    """Create a snapshot and return the tarball path. Caller must set KIROCREW_HOME.

    ``unpinnable_argv()`` is always appended: without directory descriptors staging refuses,
    and every caller would fail inside this helper. It is empty where pinning works.
    """
    args = [str(out)] + (extra_args or []) + unpinnable_argv()
    snapshot_main(args)
    tarballs = sorted(
        out.glob("kirocrew-snapshot-*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    assert tarballs, "No tarball created"
    return tarballs[0]


#: The snapshot family: the facade and every module that owns part of what it does. A
#: source scan guarding a snapshot rule reads all of them -- the code a rule is about can
#: live in any one of them, and a scan of the facade alone would pass by not looking.
SNAPSHOT_FAMILY = (
    "snapshot.py",
    "snapshot_components.py",
    "snapshot_archive.py",
    "snapshot_restore.py",
    "snapshot_restore_files.py",
    "snapshot_merge.py",
    "snapshot_scratch.py",
    "snapshot_build.py",
    "snapshot_merge_driver.py",
    "snapshot_order.py",
    "snapshot_agent_config.py",
    "snapshot_left_out.py",
)


def snapshot_family_paths() -> list[Path]:
    root = Path(snapshot_mod.__file__).parent
    return [root / name for name in SNAPSHOT_FAMILY]


def snapshot_family_source() -> str:
    """Every family module's source, concatenated in :data:`SNAPSHOT_FAMILY` order."""
    return "\n".join(path.read_text(encoding="utf-8") for path in snapshot_family_paths())


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Set up source dir, output dir, and snapshot tarball."""
    src = tmp_path / "src"
    out = tmp_path / "out"
    _setup_fake_kirocrew(src)
    monkeypatch.setenv("KIROCREW_HOME", str(src))
    tarball = _make_snapshot(src, out)
    return src, out, tarball, tmp_path


# ── Snapshot Tests ────────────────────────────────────────────────────────────


class TestSnapshot:
    def test_creates_valid_tarball(self, env):
        """TEST 1"""
        _, _, tarball, tmp_path = env
        assert tarball.is_file()
        extract = tmp_path / "extract"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snaps = [d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-")]
        assert snaps
        snap = snaps[0]
        assert (snap / "memory.db").is_file()
        assert (snap / "crons.json").is_file()
        assert (snap / "config.json").is_file()
        assert (snap / "MANIFEST.json").is_file()
        assert (snap / "workspace/doc.md").is_file()
        assert (snap / "workspace/memory/history/2026-01-01.md").is_file()
        assert (snap / "skills/my-skill/SKILL.md").is_file()
        assert not (snap / "workspace/hygiene_data/week1.json").exists()
        m = json.loads((snap / "MANIFEST.json").read_text(encoding="utf-8"))
        assert m["version"] == snapshot_mod.MANIFEST_VERSION
        # v3 is additive over v2 — every v2 key is still present, so a restore built
        # before the purpose seam reads a v3 bundle correctly instead of refusing it.
        for v2_key in (
            "created_at",
            "hostname",
            "user",
            "kirocrew_dir",
            "contents",
        ):
            assert v2_key in m, v2_key
        assert m["purpose"] == "backup"
        assert m["components"]["memory"] == "unresolved"
        assert m["components"]["config"] == "unresolved"

    def test_db_content_survives(self, env):
        _, _, tarball, tmp_path = env
        extract = tmp_path / "extract2"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snap = next(d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-"))
        conn = sqlite3.connect(str(snap / "memory.db"))
        assert conn.execute("SELECT count(*) FROM semantic_memory").fetchone()[0] == 2
        conn.close()

    def test_state_files_captured(self, env):
        _, _, tarball, tmp_path = env
        extract = tmp_path / "extract3"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snap = next(d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-"))
        for f in (
            "telemetry_salt",
            "notifications.jsonl",
            "project_dir",
            "workspace_dir",
            "plan_memory/plan1.json",
        ):
            assert (snap / f).is_file(), f"{f} missing"

    def test_keep_prunes(self, env, monkeypatch):
        """TEST 2"""
        src, _, _, tmp_path = env
        out2 = tmp_path / "out2"
        out2.mkdir()
        for i in range(3):
            (out2 / f"kirocrew-snapshot-2026010{i}T000000Z.tar.gz").write_text("fake")
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        snapshot_main([str(out2), "--keep", "2"] + unpinnable_argv())
        total = len(list(out2.glob("kirocrew-snapshot-*.tar.gz")))
        assert total == 2

    def test_list(self, env, capsys, monkeypatch):
        """TEST 3"""
        src, out, _, _ = env
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        snapshot_main([str(out), "--list"])
        assert "kirocrew-snapshot-" in capsys.readouterr().out

    def test_keep_zero_errors(self, env, capsys, monkeypatch):
        """TEST 29 partial"""
        src, _, _, tmp_path = env
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        # argparse will raise SystemExit for --keep 0 since we validate > 0
        # But our validation is post-parse, so it returns 1
        ret = snapshot_main([str(tmp_path / "x"), "--keep", "0"])
        assert ret == 1
        assert "positive integer" in capsys.readouterr().out


# ── Restore Tests ─────────────────────────────────────────────────────────────


class TestRestoreDryRun:
    def test_dry_run(self, env, capsys, monkeypatch):
        """TEST 4"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh4"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main([str(tarball), "--dry-run", "--mode", "replace", "--force"])
        assert "Dry run" in capsys.readouterr().out
        assert not (fresh / "memory.db").exists()


class TestRestoreReplace:
    def test_replace_fresh(self, env, capsys, monkeypatch):
        """TEST 5"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh5"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ret = restore_main([str(tarball), "--mode", "replace", "--force"] + unpinnable_argv())
        assert ret == 0
        assert (fresh / "memory.db").is_file()
        assert (fresh / _CRONS_FILE).is_file()
        assert (fresh / "config.json").is_file()
        assert (fresh / "workspace/doc.md").is_file()
        assert (fresh / "skills/my-skill/SKILL.md").is_file()
        assert (fresh / "notifications.jsonl").is_file()
        assert (fresh / "plan_memory/plan1.json").is_file()
        conn = sqlite3.connect(str(fresh / "memory.db"))
        assert conn.execute("SELECT count(*) FROM semantic_memory").fetchone()[0] == 2
        conn.close()
        assert "integrity" in capsys.readouterr().out

    def test_replace_backs_up(self, env, monkeypatch):
        """TEST 6"""
        _, _, tarball, tmp_path = env
        existing = tmp_path / "existing6"
        _setup_fake_kirocrew(existing)
        (existing / "workspace/original.md").write_text("original")
        monkeypatch.setenv("KIROCREW_HOME", str(existing))
        restore_main([str(tarball), "--mode", "replace", "--force"] + unpinnable_argv())
        backups = [
            d for d in existing.iterdir() if d.is_dir() and d.name.startswith("pre-restore-")
        ]
        assert backups
        assert (backups[0] / "memory.db").is_file()
        # The backup captures whatever was in 'existing' before restore, including
        # local-only files that bundles exclude.
        assert (backups[0] / "telemetry_salt").is_file()
        # original.md should be gone (replaced by snapshot content)
        assert not (existing / "workspace/original.md").exists()

    def test_replace_backs_up_directories(self, env, monkeypatch):
        """TEST 24"""
        _, _, tarball, tmp_path = env
        existing = tmp_path / "existing24"
        _setup_fake_kirocrew(existing)
        (existing / "workspace/local_only.md").write_text("local-only-file")
        monkeypatch.setenv("KIROCREW_HOME", str(existing))
        restore_main([str(tarball), "--mode", "replace", "--force"] + unpinnable_argv())
        backups = [
            d for d in existing.iterdir() if d.is_dir() and d.name.startswith("pre-restore-")
        ]
        assert backups
        assert (backups[0] / "workspace/local_only.md").is_file()

    @requires_symlinks
    def test_replace_swaps_nothing_when_a_tree_backup_refuses(self, env, monkeypatch):
        """Ordering ratchet, failure mode 3.

        The ENTIRE rollback set must exist before the first core-file swap. A
        tree backup can refuse through its fatal skip reporter (a symlink in
        the live tree is the injectable case), and that refusal must arrive
        with every live core file untouched, never new databases beside old trees.
        """
        _, _, tarball, tmp_path = env
        existing = tmp_path / "existing2844"
        _setup_fake_kirocrew(existing)
        # Make the live core files byte-distinguishable from the snapshot's, so
        # "unchanged" below cannot pass by the two sides being identical.
        conn = sqlite3.connect(str(existing / "memory.db"))
        conn.execute(
            "INSERT INTO semantic_memory"
            " (key, value_json, confidence, source, created_at, updated_at)"
            " VALUES ('local.only', '\"survivor\"', 0.9, 'test', '2026-01-02', '2026-01-02')"
        )
        conn.commit()
        conn.close()
        (existing / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (existing / _CRONS_FILE).write_text('{"version": 2, "jobs": []}')
        # A symlink inside the live workspace is an entry the pinned backup walk
        # skips, and the backup pass reports skips through fatal_skip_reporter,
        # which refuses the whole replace.
        os.symlink(str(existing / "workspace/doc.md"), str(existing / "workspace/alias.md"))
        before_db = (existing / "memory.db").read_bytes()
        before_crons = (existing / _CRONS_FILE).read_bytes()
        monkeypatch.setenv("KIROCREW_HOME", str(existing))

        ret = restore_main([str(tarball), "--mode", "replace", "--force"])

        assert ret == 1
        assert (existing / "memory.db").read_bytes() == before_db
        assert (existing / _CRONS_FILE).read_bytes() == before_crons

    @pytest.mark.parametrize("pinned", [False, True], ids=["by_name", "pinned"])
    def test_replace_endorses_the_restored_config(self, env, monkeypatch, pinned):
        """A restore is the owner's write: where the sandbox seals config.json, the
        restored file takes effect instead of loading as the endorsed copy it replaced."""
        from kiro_crew.config import loosening_provenance as lp
        from kiro_crew.config.loader import read_config_for_update

        if pinned and unpinnable_argv():
            pytest.skip("no pinned staging on this platform")
        by_name: list[str] = []
        if not pinned:
            # The by-name branch `_backup_and_copy` takes where staging is not pinned.
            def _unpinned(**kwargs) -> bool:
                by_name.append(kwargs["what"])
                return False

            monkeypatch.setattr(snapshot_mod, "_staging_is_pinned", _unpinned)
        _, _, tarball, tmp_path = env
        existing = tmp_path / "existing-endorse"
        _setup_fake_kirocrew(existing)
        (existing / "config.json").write_text('{"agent": {"model": "old"}}')
        monkeypatch.setenv("KIROCREW_HOME", str(existing))
        monkeypatch.setattr(lp, "enforcement_active", lambda: True)
        lp.record("config.json", (existing / "config.json").read_bytes(), strict=True)

        assert (
            restore_main(
                [str(tarball), "--mode", "replace", "--force", "--include-config"]
                + unpinnable_argv()
            )
            == 0
        )

        assert ("restore of 'config'" in by_name) is not pinned, by_name
        assert read_config_for_update(existing / "config.json")["agent"]["model"] == "test"
        assert lp.endorsed_bytes("config.json") == (existing / "config.json").read_bytes()
        assert lp.pending_changes() == []

    def test_failed_replace_puts_the_endorsed_config_back(self, env, monkeypatch):
        from kiro_crew.config import loosening_provenance as lp

        _, _, tarball, tmp_path = env
        existing = tmp_path / "existing-endorse-rollback"
        _setup_fake_kirocrew(existing)
        (existing / "config.json").write_text('{"agent": {"model": "old"}}')
        before = (existing / "config.json").read_bytes()
        monkeypatch.setenv("KIROCREW_HOME", str(existing))
        monkeypatch.setattr(lp, "enforcement_active", lambda: True)
        lp.record("config.json", before, strict=True)

        real = snapshot_mod._do_replace_mutations

        def _fail_after_installing(*args, **kwargs):
            real(*args, **kwargs)  # config.json is installed and endorsed by now
            raise RuntimeError("late failure")

        monkeypatch.setattr(snapshot_mod, "_do_replace_mutations", _fail_after_installing)
        with pytest.raises(RuntimeError):
            restore_main(
                [str(tarball), "--mode", "replace", "--force", "--include-config"]
                + unpinnable_argv()
            )

        assert (existing / "config.json").read_bytes() == before
        assert lp.endorsed_bytes("config.json") == before
        assert lp.pending_changes() == []


class TestRestoreMergeEndorses:
    def test_merge_endorses_a_config_it_restores_because_it_was_missing(self, env, monkeypatch):
        from kiro_crew.config import loosening_provenance as lp
        from kiro_crew.config.loader import read_config_for_update

        _, _, tarball, tmp_path = env
        existing = tmp_path / "existing-merge-endorse"
        _setup_fake_kirocrew(existing)
        monkeypatch.setenv("KIROCREW_HOME", str(existing))
        monkeypatch.setattr(lp, "enforcement_active", lambda: True)
        lp.record("config.json", b'{"agent": {"model": "old"}}', strict=True)
        (existing / "config.json").unlink()

        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())

        assert read_config_for_update(existing / "config.json")["agent"]["model"] == "test"
        assert lp.pending_changes() == []


class TestRestoreMerge:
    def test_merge_memory_dedup(self, env, monkeypatch):
        """TEST 7"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst7"
        _setup_fake_kirocrew(dst)
        conn = sqlite3.connect(str(dst / "memory.db"))
        conn.execute(
            "INSERT INTO semantic_memory (key, value_json, confidence, source, "
            "created_at, updated_at) VALUES ('dst.only', '\"local\"', 0.9, "
            "'test', '2026-02-01', '2026-02-01')"
        )
        conn.execute(
            "UPDATE semantic_memory SET value_json='\"modified\"' " "WHERE key='test.key1'"
        )
        conn.commit()
        conn.close()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        conn = sqlite3.connect(str(dst / "memory.db"))
        val = conn.execute(
            "SELECT value_json FROM semantic_memory " "WHERE key='dst.only'"
        ).fetchone()[0]
        assert val == '"local"'
        val = conn.execute(
            "SELECT value_json FROM semantic_memory " "WHERE key='test.key1'"
        ).fetchone()[0]
        assert val == '"modified"'
        conn.close()

    @pytest.mark.parametrize(("bundle_space", "kept"), [("sigB", 1), ("sigA", 0), (None, 0)])
    def test_merge_keeps_bundle_vectors_only_from_the_live_space(
        self, tmp_path, bundle_space, kept
    ):
        """A vector from another embedding space would be scored as the live model's."""
        bundle, live = tmp_path / "bundle", tmp_path / "live"
        for home, space in ((bundle, bundle_space), (live, "sigB")):
            _setup_fake_kirocrew(home)
            conn = sqlite3.connect(str(home / "memory.db"))
            conn.execute("UPDATE semantic_memory SET embedding = x'01'")
            conn.execute("UPDATE episodic_memories SET embedding = x'01'")
            if space is not None:
                conn.executescript(MEMORY_META_SQL)
                conn.execute(
                    "INSERT INTO memory_meta VALUES ('embedding_space_sig', ?, 'c')", (space,)
                )
            conn.commit()
            conn.close()
        conn = sqlite3.connect(str(bundle / "memory.db"))
        conn.execute(
            "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at, "
            "embedding) VALUES ('bundle.only', '1', 't', 'c', 'u', x'02')"
        )
        conn.execute(
            "INSERT INTO episodic_memories (id, text, created_at, embedding) "
            "VALUES ('ep.bundle', 'e', 'c', x'02')"
        )
        conn.commit()
        conn.close()

        assert snapshot_mod._merge_memory(bundle / "memory.db", live / "memory.db")

        conn = sqlite3.connect(str(live / "memory.db"))
        has_vector = dict(
            conn.execute(
                "SELECT key, embedding IS NOT NULL FROM semantic_memory "
                "UNION ALL SELECT id, embedding IS NOT NULL FROM episodic_memories"
            ).fetchall()
        )
        conn.close()
        assert has_vector == {
            "test.key1": 1,
            "test.key2": 1,
            "bundle.only": kept,
            "ep1": 1,
            "ep2": 1,
            "ep.bundle": kept,
        }

    @requires_o_nofollow
    def test_a_refused_notification_record_exits_1_instead_of_tracebacking(
        self, tmp_path, monkeypatch, capsys
    ):
        """The CLI must report a refusal, not crash with it.

        ``restore_main`` must catch ``UnreadableRecord`` from ``_merge_notifications``
        alongside its other arms. Driven end to end because the property is what the
        BOUNDARY does with the exception; a unit test on the merge passes either way.
        """
        src, out, dst = tmp_path / "src9", tmp_path / "out9", tmp_path / "dst9"
        _setup_fake_kirocrew(src)
        # Both sides must have the file or the merge is never reached: a missing
        # destination takes the copy branch instead.
        (src / "notifications.jsonl").write_bytes(b'{"ts":1,"msg":"from snapshot"}\n')
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        tarball = _make_snapshot(src, out)

        _setup_fake_kirocrew(dst)
        # 0xff is invalid UTF-8 anywhere, which is how a real file gets here.
        (dst / "notifications.jsonl").write_bytes(b'{"ts":2,"msg":"\xff"}\n')
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())

        assert ret == 1, "a refusal must be an exit code, not an exception"
        out_text = capsys.readouterr().out
        assert "not valid UTF-8" in out_text, "the refusal must say WHY"
        assert out_text.count("❌") >= 1, "reported through the same channel as its neighbours"

    def test_merge_cron_dedup(self, env, monkeypatch):
        """TEST 8"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst8"
        _setup_fake_kirocrew(dst)
        before = len(json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))["jobs"])
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        after = len(json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))["jobs"])
        assert before == after

    def test_merge_new_cron(self, env, monkeypatch):
        """TEST 9"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst9"
        _setup_fake_kirocrew(dst)
        d = json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))
        d["jobs"][0]["name"] = "different-job"
        (dst / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (dst / _CRONS_FILE).write_text(json.dumps(d))
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        count = len(json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))["jobs"])
        assert count == 2

    def test_merge_malformed_snapshot_crons_skips_without_changing_local_file(
        self, env, capsys, monkeypatch
    ):
        src, _, _, tmp_path = env
        (src / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (src / _CRONS_FILE).write_text("{malformed", encoding="utf-8")
        tarball = _make_snapshot(src, tmp_path / "malformed-snapshot-out")
        dst = tmp_path / "dst_malformed_snapshot_crons"
        _setup_fake_kirocrew(dst)
        before = (dst / _CRONS_FILE).read_bytes()

        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main(
            [str(tarball), "--mode", "merge", "--components", "crons", "--force"]
            + unpinnable_argv()
        )

        assert ret == 0
        assert (dst / _CRONS_FILE).read_bytes() == before
        output = capsys.readouterr().out
        assert "crons.json" in output
        assert "skipping cron merge" in output

    def test_merge_malformed_local_crons_skips_without_changing_local_file(
        self, env, capsys, monkeypatch
    ):
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst_malformed_local_crons"
        _setup_fake_kirocrew(dst)
        malformed = b"{malformed"
        (dst / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (dst / _CRONS_FILE).write_bytes(malformed)

        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main(
            [str(tarball), "--mode", "merge", "--components", "crons", "--force"]
            + unpinnable_argv()
        )

        assert ret == 0
        assert (dst / _CRONS_FILE).read_bytes() == malformed
        output = capsys.readouterr().out
        assert str(dst / _CRONS_FILE) in output
        assert "skipping cron merge" in output

    def test_merge_workspace_no_overwrite(self, env, monkeypatch):
        """TEST 10"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst10"
        _setup_fake_kirocrew(dst)
        (dst / "workspace/doc.md").write_text("local version")
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        assert (dst / "workspace/doc.md").read_text(encoding="utf-8") == "local version"

    def test_merge_episodic_facts_edges(self, env, monkeypatch):
        """TEST 12"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst12"
        _setup_fake_kirocrew(dst)
        conn = sqlite3.connect(str(dst / "memory.db"))
        conn.execute(
            "INSERT INTO episodic_memories (id, text, created_at) "
            "VALUES ('ep_local', 'local episode', '2026-02-01')"
        )
        conn.commit()
        conn.close()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        conn = sqlite3.connect(str(dst / "memory.db"))
        assert conn.execute("SELECT count(*) FROM episodic_memories").fetchone()[0] == 3
        assert conn.execute("SELECT count(*) FROM knowledge_facts").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM knowledge_edges").fetchone()[0] == 1
        conn.close()

    def test_merge_import_count_accurate(self, env, capsys, monkeypatch):
        """TEST 13"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst13"
        _setup_fake_kirocrew(dst)
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert "Semantic Memory imported: 0" in capsys.readouterr().out

    def test_merge_import_count_one_new(self, env, capsys, monkeypatch):
        """TEST 13b"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst13b"
        _setup_fake_kirocrew(dst)
        conn = sqlite3.connect(str(dst / "memory.db"))
        conn.execute("DELETE FROM semantic_memory WHERE key='test.key2'")
        conn.commit()
        conn.close()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert "Semantic Memory imported: 1" in capsys.readouterr().out

    @requires_o_nofollow
    def test_merge_notifications(self, env, monkeypatch):
        """TEST 14"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst14"
        _setup_fake_kirocrew(dst)
        (dst / "notifications.jsonl").write_text('{"ts":"2026-02-01","msg":"local"}\n')
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        lines = (dst / "notifications.jsonl").read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 2

    def test_merge_plan_memory(self, env, monkeypatch):
        """TEST 15"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst15"
        _setup_fake_kirocrew(dst)
        (dst / "plan_memory/local_plan.json").write_text("local plan")
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        assert (dst / "plan_memory/plan1.json").is_file()
        assert (dst / "plan_memory/local_plan.json").read_text(encoding="utf-8") == "local plan"

    def test_merge_still_imports_other_components_after_a_crons_refusal(
        self, tmp_path, monkeypatch
    ):
        """One unreadable component must not abort the whole merge."""
        src = tmp_path / "src-partial"
        _setup_fake_kirocrew(src)
        (src / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (src / _CRONS_FILE).write_text("{not json", encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        tarball = _make_snapshot(src, tmp_path / "out-partial")

        dst = tmp_path / "dst-partial"
        _setup_fake_kirocrew(dst)
        (dst / "telemetry_salt").unlink()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        assert restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv()) == 0
        assert (dst / "telemetry_salt").is_file()

    def test_merge_refuses_a_crons_file_that_is_not_an_object(self, env, capsys, monkeypatch):
        """Valid JSON is not a valid cron file; `jobs` is looked up on it."""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst-list-crons"
        _setup_fake_kirocrew(dst)
        (dst / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (dst / _CRONS_FILE).write_text('["not", "a", "cron file"]', encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())

        assert ret == 0
        assert "skipping" in capsys.readouterr().out.lower()

    @pytest.mark.parametrize(
        "body",
        [
            '{"jobs": null}',  # present but not iterable
            '{"jobs": "not-a-list"}',  # iterable, but of characters
            '{"jobs": [123]}',  # a list whose entries have no .get
            '{"jobs": [{"name": []}]}',  # a present name must be hashable text
            '{"jobs": [{"name": "\\ud800"}]}',  # a lone surrogate cannot be UTF-8 encoded
        ],
    )
    def test_merge_refuses_a_crons_file_whose_jobs_are_the_wrong_shape(
        self, env, capsys, monkeypatch, body
    ):
        """The merge reads each job and hashes present names, so the shape it
        relies on has to hold before it starts."""
        _, _, tarball, tmp_path = env
        dst = tmp_path / f"dst-shape-{abs(hash(body))}"
        _setup_fake_kirocrew(dst)
        (dst / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (dst / _CRONS_FILE).write_text(body, encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())

        assert ret == 0
        assert "skipping" in capsys.readouterr().out.lower()
        assert (dst / _CRONS_FILE).read_text(encoding="utf-8") == body

    def test_merge_refuses_an_incoming_crons_file_with_a_non_object_job(
        self, tmp_path, capsys, monkeypatch
    ):
        """Same contract on the incoming side."""
        src = tmp_path / "src-bad-job"
        _setup_fake_kirocrew(src)
        (src / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (src / _CRONS_FILE).write_text('{"jobs": [123]}', encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        tarball = _make_snapshot(src, tmp_path / "out-bad-job")

        dst = tmp_path / "dst-bad-job"
        _setup_fake_kirocrew(dst)
        keep = (dst / _CRONS_FILE).read_text(encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())

        assert ret == 0
        assert "skipping" in capsys.readouterr().out.lower()
        assert (dst / _CRONS_FILE).read_text(encoding="utf-8") == keep

    def test_merge_treats_a_missing_jobs_key_as_empty(self, env, monkeypatch):
        """Preservation: absent `jobs` already meant "no jobs" and still does."""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst-no-jobs-key"
        _setup_fake_kirocrew(dst)
        (dst / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (dst / _CRONS_FILE).write_text('{"version": 1}', encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        assert restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv()) == 0

        merged = json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))
        assert len(merged["jobs"]) == 1

    def test_merge_still_imports_a_well_formed_crons_file(self, env, monkeypatch):
        """Preservation: the guard must not change the ordinary merge."""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst-good-crons"
        _setup_fake_kirocrew(dst)
        d = json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))
        d["jobs"][0]["name"] = "different-job"
        (dst / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (dst / _CRONS_FILE).write_text(json.dumps(d))
        monkeypatch.setenv("KIROCREW_HOME", str(dst))

        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())

        assert len(json.loads((dst / _CRONS_FILE).read_text(encoding="utf-8"))["jobs"]) == 2

    def test_merge_restores_missing_security(self, env, capsys, monkeypatch):
        """TEST 16"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst16"
        _setup_fake_kirocrew(dst)
        (dst / "telemetry_salt").unlink()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert (dst / "telemetry_salt").is_file()
        assert "telemetry_salt: restored" in capsys.readouterr().out

    def test_merge_fresh_copies_memory(self, env, capsys, monkeypatch):
        """TEST 26"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh26"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main(
            [str(tarball), "--mode", "merge", "--components", "memory", "--force"]
            + unpinnable_argv()
        )
        assert (fresh / "memory.db").is_file()
        assert "copied" in capsys.readouterr().out

    @requires_o_nofollow
    def test_merge_notifications_dedup(self, env, capsys, monkeypatch):
        """TEST 25"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst25"
        _setup_fake_kirocrew(dst)
        # Same ts as snapshot
        (dst / "notifications.jsonl").write_text('{"ts":"2026-01-01","msg":"test"}\n')
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main(
            [str(tarball), "--mode", "merge", "--components", "notifications", "--force"]
            + unpinnable_argv()
        )
        lines = (dst / "notifications.jsonl").read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 1
        assert "Notifications imported: 0" in capsys.readouterr().out


class TestNoModeIsRefused:
    def test_fresh_home_is_refused(self, env, capsys, monkeypatch):
        """TEST 11a"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh11"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        assert restore_main([str(tarball), "--force"]) == 1
        assert "--mode replace" in capsys.readouterr().out
        assert not (fresh / "memory.db").exists()

    def test_existing_home_is_refused(self, env, capsys, monkeypatch):
        """TEST 11b"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst11"
        _setup_fake_kirocrew(dst)
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        assert restore_main([str(tarball), "--force"]) == 1
        assert "--mode merge" in capsys.readouterr().out


class TestComponents:
    def test_list_components(self, capsys):
        """TEST 18"""
        restore_main(["--list-components"])
        out = capsys.readouterr().out
        for c in ("memory", "crons", "config", "skills", "workspace", "notifications", "security"):
            assert c in out

    def test_memory_only(self, env, monkeypatch):
        """TEST 19"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh19"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main(
            [str(tarball), "--mode", "replace", "--components", "memory", "--force"]
            + unpinnable_argv()
        )
        assert (fresh / "memory.db").is_file()
        assert not (fresh / _CRONS_FILE).exists()
        assert not (fresh / "config.json").exists()
        assert not (fresh / "skills").exists()
        assert not (fresh / "notifications.jsonl").exists()

    def test_crons_and_skills(self, env, monkeypatch):
        """TEST 20"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh20"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main(
            [str(tarball), "--mode", "replace", "--components", "crons,skills", "--force"]
            + unpinnable_argv()
        )
        assert (fresh / _CRONS_FILE).is_file()
        assert (fresh / "skills/my-skill/SKILL.md").is_file()
        assert not (fresh / "memory.db").exists()
        assert not (fresh / "config.json").exists()

    def test_components_merge(self, env, monkeypatch):
        """TEST 21"""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst21"
        _setup_fake_kirocrew(dst)
        (dst / _CRONS_FILE).unlink()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        restore_main(
            [str(tarball), "--mode", "merge", "--components", "crons", "--force"]
            + unpinnable_argv()
        )
        assert (dst / _CRONS_FILE).is_file()
        conn = sqlite3.connect(str(dst / "memory.db"))
        assert conn.execute("SELECT count(*) FROM semantic_memory").fetchone()[0] == 2
        conn.close()

    def test_invalid_component(self, env, capsys, monkeypatch):
        """TEST 22"""
        _, _, tarball, tmp_path = env
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        ret = restore_main([str(tarball), "--components", "bogus", "--force"])
        assert ret == 1
        out = capsys.readouterr().out
        # The refusal must name the offending component and the known set, so the
        # operator can fix the invocation without reading the source.
        assert "unknown component" in out.lower()
        assert "bogus" in out
        assert "memory" in out

    def test_all_components(self, env, monkeypatch):
        """TEST 23"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh23"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main([str(tarball), "--mode", "replace", "--force"] + unpinnable_argv())
        assert (fresh / "memory.db").is_file()
        assert (fresh / _CRONS_FILE).is_file()
        assert (fresh / "config.json").is_file()
        assert (fresh / "skills/my-skill/SKILL.md").is_file()
        assert (fresh / "notifications.jsonl").is_file()
        assert (fresh / "telemetry_salt").is_file()


class TestIntegrity:
    def test_integrity_check(self, env, capsys, monkeypatch):
        """TEST 17"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh17"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main([str(tarball), "--mode", "replace", "--force"] + unpinnable_argv())
        assert "integrity: OK" in capsys.readouterr().out

    def test_fts_missing_warning(self, env, capsys, monkeypatch):
        """TEST 31"""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh31"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        restore_main(
            [str(tarball), "--mode", "replace", "--components", "memory", "--force"]
            + unpinnable_argv()
        )
        capsys.readouterr()  # discard first call's output
        # Remove index db
        (fresh / "memory_index.db").unlink(missing_ok=True)
        # Re-run merge to trigger warning
        restore_main(
            [str(tarball), "--mode", "merge", "--components", "memory", "--force"]
            + unpinnable_argv()
        )
        assert "memory_index.db is missing" in capsys.readouterr().out


class TestSecurity:
    def test_data_filter_drops_sel_hmac_key_at_trust_path(self):
        """The SEL key moved to trust/sel_hmac.key; NEVER_SNAPSHOT_FILES is
        matched by BASENAME so the key must be dropped from a bundle at BOTH
        the new and the legacy location."""
        from kiro_crew.snapshot import _data_filter

        legacy = tarfile.TarInfo(name="snap/sel_hmac.key")
        assert _data_filter(legacy) is None
        new = tarfile.TarInfo(name="snap/trust/sel_hmac.key")
        assert _data_filter(new) is None
        # An unrelated file in a trust/ dir is NOT dropped (basename match only).
        other = tarfile.TarInfo(name="snap/trust/notes.txt")
        assert _data_filter(other) is not None

    def test_data_filter_drops_special_files(self):
        """_data_filter claims tarfile "data" filter equivalence, and the
        data filter refuses special files. A FIFO or device member must be
        dropped, not staged: a later restore pass that opens a staged FIFO
        for reading blocks on a writer that never comes."""
        from kiro_crew.snapshot import _data_filter

        fifo = tarfile.TarInfo(name="snap/workspace/pipe")
        fifo.type = tarfile.FIFOTYPE
        assert _data_filter(fifo) is None
        device = tarfile.TarInfo(name="snap/workspace/node")
        device.type = tarfile.CHRTYPE
        assert _data_filter(device) is None
        # Regular files and directories still pass.
        regular = tarfile.TarInfo(name="snap/workspace/file.txt")
        assert _data_filter(regular) is not None
        directory = tarfile.TarInfo(name="snap/workspace")
        directory.type = tarfile.DIRTYPE
        assert _data_filter(directory) is not None

    def test_symlink_filtered_out(self, env, monkeypatch):
        """TEST 30 — symlinks are silently dropped by _data_filter."""
        src, _, _, tmp_path = env
        out = tmp_path / "sym_out"
        out.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        tarball = _make_snapshot(src, out)

        # Extract, re-tar, and inject the symlink as a tar member: the
        # restore filter reads tar metadata, so no host symlink is needed.
        extract = tmp_path / "sym_extract"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snap = next(d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-"))
        evil_tar = tmp_path / "evil.tar.gz"
        with tarfile.open(str(evil_tar), "w:gz") as tar:
            tar.add(str(snap), arcname=snap.name)
            link = tarfile.TarInfo(name=f"{snap.name}/evil_link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            tar.addfile(link)

        fresh = tmp_path / "fresh30"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ret = restore_main([str(evil_tar), "--mode", "replace", "--force"] + unpinnable_argv())
        # Symlink is filtered out by _data_filter, restore succeeds
        assert ret == 0
        assert not (fresh / "evil_link").exists()

    def test_mode_without_value(self, env, monkeypatch):
        """TEST 28"""
        _, _, tarball, _ = env
        # argparse handles this — --mode without value raises SystemExit
        with pytest.raises(SystemExit):
            restore_main([str(tarball), "--mode"])

    def test_path_traversal_filtered(self, env, capsys, monkeypatch):
        _, _, _, tmp_path = env
        evil_tar = tmp_path / "traversal.tar.gz"
        with tarfile.open(str(evil_tar), "w:gz") as tar:
            # Add a valid snapshot dir so extraction finds something
            info = tarfile.TarInfo(name="kirocrew-snapshot-20260101T000000Z/")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
            # Add traversal entry — will be filtered
            info2 = tarfile.TarInfo(name="kirocrew-snapshot-20260101T000000Z/../../../etc/passwd")
            info2.size = 0
            tar.addfile(info2)
        fresh = tmp_path / "fresh_traversal"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ret = restore_main([str(evil_tar), "--mode", "replace", "--force"] + unpinnable_argv())
        # Traversal entry filtered out, restore proceeds
        assert ret == 0
        # Verify no "passwd" file anywhere under restore dir
        assert not any(p.name == "passwd" for p in fresh.rglob("*"))
        # Also verify it didn't escape to tmp_path
        assert not (tmp_path / "etc" / "passwd").exists()

    def test_absolute_path_filtered(self, env, capsys, monkeypatch):
        _, _, _, tmp_path = env
        evil_tar = tmp_path / "abspath.tar.gz"
        with tarfile.open(str(evil_tar), "w:gz") as tar:
            info = tarfile.TarInfo(name="kirocrew-snapshot-20260101T000000Z/")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
            info2 = tarfile.TarInfo(name="/etc/passwd")
            info2.size = 0
            tar.addfile(info2)
        fresh = tmp_path / "fresh_abspath"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ret = restore_main([str(evil_tar), "--mode", "replace", "--force"] + unpinnable_argv())
        assert ret == 0
        assert not any(p.name == "passwd" for p in fresh.rglob("*"))

    def test_hardlink_filtered(self, env, capsys, monkeypatch):
        _, _, _, tmp_path = env
        evil_tar = tmp_path / "hardlink.tar.gz"
        with tarfile.open(str(evil_tar), "w:gz") as tar:
            # Add valid snapshot dir
            info = tarfile.TarInfo(name="kirocrew-snapshot-20260101T000000Z/")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
            info2 = tarfile.TarInfo(name="kirocrew-snapshot-20260101T000000Z/evil")
            info2.type = tarfile.LNKTYPE
            info2.linkname = "kirocrew-snapshot-20260101T000000Z/memory.db"
            tar.addfile(info2)
        fresh = tmp_path / "fresh_hardlink"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ret = restore_main([str(evil_tar), "--mode", "replace", "--force"] + unpinnable_argv())
        assert ret == 0
        assert not (fresh / "evil").exists()


class TestIntegrityFailure:
    def test_integrity_failure(self, env, capsys, monkeypatch):
        src, _, tarball, tmp_path = env
        extract = tmp_path / "corrupt_extract"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snap = next(d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-"))
        (snap / "memory.db").write_bytes(b"not a valid sqlite database")
        corrupt_tar = tmp_path / "corrupt.tar.gz"
        with tarfile.open(str(corrupt_tar), "w:gz") as tar:
            tar.add(str(snap), arcname=snap.name)
        fresh = tmp_path / "fresh_corrupt"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ret = restore_main([str(corrupt_tar), "--mode", "replace", "--force"])
        assert ret == 1
        assert "integrity check failed" in capsys.readouterr().out


class TestParsedNamespace:
    """Exercise the parsed= keyword path used by cli.py in production."""

    def test_snapshot_via_parsed_namespace(self, env, monkeypatch):
        src, _, _, tmp_path = env
        out = tmp_path / "out_parsed"
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        ns = argparse.Namespace(
            output_dir=str(out),
            keep=7,
            list_snapshots=False,
            allow_unpinned=bool(unpinnable_argv()),
        )
        ret = snapshot_main(parsed=ns)
        assert ret == 0
        assert list(out.glob("kirocrew-snapshot-*.tar.gz"))

    def test_restore_via_parsed_namespace(self, env, monkeypatch):
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh_parsed"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        ns = argparse.Namespace(
            snapshot=str(tarball),
            mode="replace",
            dry_run=False,
            components=None,
            list_components=False,
            force=True,
            allow_unpinned=bool(unpinnable_argv()),
        )
        ret = restore_main(parsed=ns)
        assert ret == 0
        assert (fresh / "memory.db").is_file()


# ── Comment 8: New edge-case tests ───────────────────────────────────────────


class TestSchemaIncompatibleMerge:
    def test_merge_incompatible_schema(self, env, capsys, monkeypatch):
        """Merge gracefully skips tables that don't exist in source."""
        _, _, tarball, tmp_path = env
        dst = tmp_path / "dst_schema"
        _setup_fake_kirocrew(dst)
        # Drop a table from destination to simulate schema mismatch
        conn = sqlite3.connect(str(dst / "memory.db"))
        conn.execute("DROP TABLE knowledge_edges")
        conn.commit()
        conn.close()
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(tarball), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        out = capsys.readouterr().out
        assert "Semantic Memory imported" in out


class TestCorruptSourceDB:
    def test_merge_corrupt_source_db(self, env, capsys, monkeypatch):
        """Merge with corrupt source DB skips merge gracefully."""
        src, _, _, tmp_path = env
        out = tmp_path / "corrupt_src_out"
        out.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        tarball = _make_snapshot(src, out)

        # Extract, corrupt memory.db, re-tar
        extract = tmp_path / "corrupt_src_extract"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snap = next(d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-"))
        (snap / "memory.db").write_bytes(b"corrupt data here")
        corrupt_tar = tmp_path / "corrupt_src.tar.gz"
        with tarfile.open(str(corrupt_tar), "w:gz") as tar:
            tar.add(str(snap), arcname=snap.name)

        dst = tmp_path / "dst_corrupt_src"
        _setup_fake_kirocrew(dst)
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        ret = restore_main([str(corrupt_tar), "--mode", "merge", "--force"] + unpinnable_argv())
        assert ret == 0
        out_text = capsys.readouterr().out
        assert "Source DB" in out_text or "Merge complete" in out_text

    def test_refused_memory_merge_prints_no_success_tick(self, env, capsys, monkeypatch):
        """A merge refused for a corrupt source memory.db imports nothing, so it must not tick memory."""
        src, _, _, tmp_path = env
        out = tmp_path / "tick_src_out"
        out.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        tarball = _make_snapshot(src, out)

        extract = tmp_path / "tick_extract"
        extract.mkdir()
        with tarfile.open(str(tarball)) as tar:
            tar.extractall(extract, filter=lambda t, _d="": t)
        snap = next(d for d in extract.iterdir() if d.name.startswith("kirocrew-snapshot-"))
        (snap / "memory.db").write_bytes(b"corrupt data here")
        corrupt_tar = tmp_path / "tick_corrupt.tar.gz"
        with tarfile.open(str(corrupt_tar), "w:gz") as tar:
            tar.add(str(snap), arcname=snap.name)

        dst = tmp_path / "dst_tick"
        _setup_fake_kirocrew(dst)  # a live memory.db exists, so the merge branch runs
        monkeypatch.setenv("KIROCREW_HOME", str(dst))
        capsys.readouterr()
        ret = restore_main(
            [str(corrupt_tar), "--mode", "merge", "--force", "--components", "memory"]
            + unpinnable_argv()
        )
        out_text = capsys.readouterr().out
        assert ret == 0
        assert "skipping merge" in out_text
        assert "✅ memory" not in out_text


class TestGatewayRunningRefusal:
    def test_restore_refused_when_gateway_running(self, env, capsys, monkeypatch):
        """Restore refuses if gateway is running (unless --force)."""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh_gw"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "1")
        ret = restore_main([str(tarball), "--mode", "replace"])
        assert ret == 1
        assert "Gateway is running" in capsys.readouterr().out

    def test_restore_allowed_with_force(self, env, capsys, monkeypatch):
        """--force bypasses gateway check."""
        _, _, tarball, tmp_path = env
        fresh = tmp_path / "fresh_gw_force"
        fresh.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(fresh))
        monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "1")
        ret = restore_main([str(tarball), "--mode", "replace", "--force"] + unpinnable_argv())
        assert ret == 0


class TestEmptyKirocrewDir:
    def test_snapshot_empty_dir(self, tmp_path, monkeypatch):
        """Snapshot succeeds on an empty ~/.kirocrew directory."""
        empty = tmp_path / "empty_mc"
        empty.mkdir()
        out = tmp_path / "empty_out"
        monkeypatch.setenv("KIROCREW_HOME", str(empty))
        ret = snapshot_main([str(out)] + unpinnable_argv())
        assert ret == 0
        assert list(out.glob("kirocrew-snapshot-*.tar.gz"))


class TestConcurrentSnapshot:
    def test_concurrent_snapshots_unique(self, env, monkeypatch):
        """Two rapid snapshots produce distinct files."""
        src, _, _, tmp_path = env
        out = tmp_path / "concurrent_out"
        out.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        # The archive name is second-resolution (`snapshot_main` stamps it
        # `%Y%m%dT%H%M%SZ` and publishes `out / f"{name}.tar.gz"`), so two snapshots
        # taken inside one second resolve to the same path and the second overwrites
        # the first. Advance a FAKE clock one second per `now()` rather than sleeping
        # past a real second: what is under test is NAMING, and a real sleep long
        # enough to be reliable is 1.1 s charged to every run of the suite to buy a
        # gap the clock can simply be told to have. Subclassing `datetime` keeps the
        # rest of its surface intact for the other stamps in the same flow (the
        # manifest's `created_at`, the audit record), none of which this test reads.
        ticks = itertools.count()

        class _OneSecondPerCall(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=next(ticks))

        monkeypatch.setattr(snapshot_mod, "datetime", _OneSecondPerCall)
        snapshot_main([str(out)] + unpinnable_argv())
        snapshot_main([str(out)] + unpinnable_argv())
        tarballs = list(out.glob("kirocrew-snapshot-*.tar.gz"))
        assert len(tarballs) == 2
        assert tarballs[0].name != tarballs[1].name


class TestTheArchiveIsLockedDownBeforeItIsPublished:
    """The snapshot tarball can contain ``sel_hmac.key``, so it is secret-bearing.

    ``tarfile`` does not create its file ``0600``, so locking down after the rename would
    leave the archive readable at its final, predictable path on POSIX too. The ``.tmp``
    sibling is locked down before the rename, so a failure has nothing published to take back.
    """

    def test_the_lockdown_runs_before_the_archive_is_published(self, tmp_path, monkeypatch):
        from kiro_crew import platform_compat

        src = tmp_path / "src"
        out = tmp_path / "out"
        _setup_fake_kirocrew(src)
        monkeypatch.setenv("KIROCREW_HOME", str(src))

        real = platform_compat.restrict_to_owner
        locked: list[Path] = []

        def _recording(path):
            locked.append(Path(path))
            return real(path)

        monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", _recording)
        snapshot_main([str(out)] + unpinnable_argv())

        published = sorted(out.glob("kirocrew-snapshot-*.tar.gz"))
        assert published, "no snapshot was produced"
        archive_locks = [p for p in locked if p.parent == out]
        assert archive_locks, "the snapshot archive was never locked down"
        assert not [p for p in archive_locks if p in published], (
            "the archive was locked down AFTER it was published at its final "
            f"path, leaving a secret-bearing tarball readable first: {archive_locks}"
        )

    def test_a_failed_lockdown_publishes_no_archive(self, tmp_path, monkeypatch):
        """The comment promises an abort; nothing may be left at the final path."""
        src = tmp_path / "src"
        out = tmp_path / "out"
        _setup_fake_kirocrew(src)
        monkeypatch.setenv("KIROCREW_HOME", str(src))

        monkeypatch.setattr(
            "kiro_crew.platform_compat.restrict_to_owner",
            lambda path: (_ for _ in ()).throw(OSError("icacls: transient failure")),
        )

        with pytest.raises(OSError):
            snapshot_main([str(out)] + unpinnable_argv())

        assert not list(
            out.glob("kirocrew-snapshot-*.tar.gz")
        ), "an archive whose lockdown failed was left at its final path"
        assert not list(out.glob("*.tmp")), "the temp archive was not cleaned up"

    def test_a_successful_snapshot_is_still_owner_only(self, tmp_path, monkeypatch):
        """Preservation: the permission the lockdown exists to apply still lands."""
        src = tmp_path / "src"
        out = tmp_path / "out"
        _setup_fake_kirocrew(src)
        monkeypatch.setenv("KIROCREW_HOME", str(src))

        snapshot_main([str(out)] + unpinnable_argv())
        tarball = sorted(out.glob("kirocrew-snapshot-*.tar.gz"))[0]
        assert tarball.is_file()
        if os.name == "posix":
            assert tarball.stat().st_mode & 0o777 == 0o600, oct(tarball.stat().st_mode)

    @pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
    def test_the_temp_and_a_new_folder_are_owner_only_while_the_archive_is_written(
        self, tmp_path, monkeypatch
    ):
        """The bundle carries credentials, so no byte of it may sit at the umask mode.

        The modes are read on entry to the lockdown, after the whole archive is written:
        a mode that is right only after ``restrict_to_owner`` would show here as 0644.
        """
        from kiro_crew import platform_compat

        src = tmp_path / "src"
        out = tmp_path / "shared" / "out"
        _setup_fake_kirocrew(src)
        monkeypatch.setenv("KIROCREW_HOME", str(src))

        real = platform_compat.restrict_to_owner
        seen: list[tuple[int, int, int]] = []

        def _recording(path):
            p = Path(path)
            if p.parent == out:
                seen.append(
                    (
                        p.stat().st_mode & 0o777,
                        p.stat().st_size,
                        out.stat().st_mode & 0o777,
                    )
                )
            return real(path)

        monkeypatch.setattr("kiro_crew.platform_compat.restrict_to_owner", _recording)
        old_umask = os.umask(0o022)
        try:
            snapshot_main([str(out)] + unpinnable_argv())
        finally:
            os.umask(old_umask)

        assert seen, "the snapshot archive was never locked down"
        temp_mode, temp_size, folder_mode = seen[0]
        assert temp_size > 0, "the lockdown ran before the archive was written"
        assert temp_mode == 0o600, f"the temp archive was written at {oct(temp_mode)}"
        assert folder_mode == 0o700, f"the new output folder was made {oct(folder_mode)}"


class TestAHeldTempArchiveIsWaitedOut:
    """On Windows a scanner holding the new ``.tar.gz.tmp`` refuses its rename for a moment.

    The publish retries that window the way the restore and memory-backup publishes do.
    """

    @pytest.fixture
    def held(self, tmp_path, monkeypatch):
        """The output folder, and how many publish attempts are refused (``left``).

        Both rename primitives fault, so the same test runs against main's bare rename.
        """
        src = tmp_path / "src"
        _setup_fake_kirocrew(src)
        monkeypatch.setenv("KIROCREW_HOME", str(src))
        hold = {"left": 0, "tries": 0}

        def _refused_while_held(move):
            def _move(source, target, *args, **kwargs):
                if str(source).endswith(".tar.gz.tmp"):
                    hold["tries"] += 1
                    if hold["left"]:
                        hold["left"] -= 1
                        raise PermissionError(13, "The file is in use", str(source))
                return move(source, target, *args, **kwargs)

            return _move

        monkeypatch.setattr(os, "replace", _refused_while_held(os.replace))
        monkeypatch.setattr(os, "rename", _refused_while_held(os.rename))
        with atomic_write_retries_as_on_windows():
            yield tmp_path / "out", hold

    def test_a_short_hold_ends_with_the_archive_published(self, held):
        out, hold = held
        hold["left"] = 3
        assert snapshot_main([str(out)] + unpinnable_argv()) == 0
        assert len(list(out.glob("kirocrew-snapshot-*.tar.gz"))) == 1
        assert not list(out.glob("*.tmp"))
        assert hold["tries"] == 4

    def test_a_hold_past_the_retry_fails_as_before(self, held, capsys):
        # The holder lets go once the publish has given up, so the cleanup removes the temp.
        out, hold = held
        hold["left"] = 10_000
        assert snapshot_main([str(out)] + unpinnable_argv()) == 1
        assert "No snapshot was written: permission denied" in capsys.readouterr().out
        assert not list(out.glob("kirocrew-snapshot-*.tar.gz"))
        assert not list(out.glob("*.tmp"))

    def test_a_hold_that_outlasts_the_cleanup_leaves_the_temp_as_before(self, held, capsys):
        # A holder still open refuses the delete as well, so the owner-only temp stays, as on
        # main: the cleanup is not retried.
        out, hold = held
        hold["left"] = 10_000
        with unlink_sharing_violation(match=".tar.gz.tmp", times=10_000):
            assert snapshot_main([str(out)] + unpinnable_argv()) == 1
        assert "No snapshot was written: permission denied" in capsys.readouterr().out
        assert not list(out.glob("kirocrew-snapshot-*.tar.gz"))
        assert len(list(out.glob("*.tar.gz.tmp"))) == 1


class TestMergeRestoreLocksBeforePublish:
    """Merge restore of a missing security file must lock the temp first.

    Merge only copies when the destination is absent, so a restrict failure
    must leave that name uncreated rather than unlinking a published secret.
    """

    _SALT = b"s" * 32

    def test_restrict_runs_on_the_temp_not_the_published_path(self, tmp_path, monkeypatch):
        snap = tmp_path / "snap"
        home = tmp_path / "home"
        snap.mkdir()
        home.mkdir()
        (snap / "telemetry_salt").write_bytes(self._SALT)

        locked: list[Path] = []
        dest = home / "telemetry_salt"
        real = snapshot_mod.platform_compat.restrict_to_owner

        def _recording(path):
            locked.append(Path(path))
            assert not dest.exists(), "payload was published before the temp was locked"
            return real(path)

        monkeypatch.setattr(snapshot_mod.platform_compat, "restrict_to_owner", _recording)
        snapshot_mod._do_merge(snap, home, ["security"], allow_unpinned=bool(unpinnable_argv()))

        assert dest.is_file()
        assert dest.read_bytes() == self._SALT
        assert locked, "restrict_to_owner was never called"
        assert dest not in locked
        if os.name == "posix":
            assert dest.stat().st_mode & 0o777 == 0o600

    def test_a_failed_lockdown_leaves_the_destination_uncreated(self, tmp_path, monkeypatch):
        snap = tmp_path / "snap"
        home = tmp_path / "home"
        snap.mkdir()
        home.mkdir()
        (snap / "telemetry_salt").write_bytes(self._SALT)

        monkeypatch.setattr(
            snapshot_mod.platform_compat,
            "restrict_to_owner",
            lambda path: (_ for _ in ()).throw(OSError("icacls: transient failure")),
        )
        snapshot_mod._do_merge(snap, home, ["security"], allow_unpinned=bool(unpinnable_argv()))

        assert not (home / "telemetry_salt").exists()
        assert not list(home.glob("*.tmp"))

    def test_an_existing_dest_is_not_overwritten(self, tmp_path):
        src = tmp_path / "from-archive"
        dst = tmp_path / "telemetry_salt"
        src.write_bytes(self._SALT)
        dst.write_bytes(b"live")
        snapshot_mod._copy_locked(src, dst)
        assert dst.read_bytes() == b"live"

    def test_an_oversized_source_is_refused_before_publish(self, tmp_path):
        src = tmp_path / "from-archive"
        dst = tmp_path / "telemetry_salt"
        src.write_bytes(b"x" * 33)
        assert snapshot_mod._copy_locked(src, dst) is False
        assert not dst.exists()

    def test_an_oversized_salt_does_not_abort_merge(self, tmp_path):
        snap = tmp_path / "snap"
        home = tmp_path / "home"
        snap.mkdir()
        home.mkdir()
        (snap / "telemetry_salt").write_bytes(b"x" * 33)
        snapshot_mod._do_merge(snap, home, ["security"], allow_unpinned=bool(unpinnable_argv()))
        assert not (home / "telemetry_salt").exists()

    def test_a_dest_created_before_link_is_not_clobbered(self, tmp_path, monkeypatch):
        src = tmp_path / "from-archive"
        dst = tmp_path / "telemetry_salt"
        src.write_bytes(self._SALT)
        real_link = os.link

        def _link(source, dest):
            Path(dest).write_bytes(b"live")
            return real_link(source, dest)

        monkeypatch.setattr(snapshot_mod.os, "link", _link)
        snapshot_mod._copy_locked(src, dst)
        assert dst.read_bytes() == b"live"

    def test_a_hardlink_failure_does_not_abort_merge(self, tmp_path, monkeypatch):
        snap = tmp_path / "snap"
        home = tmp_path / "home"
        snap.mkdir()
        home.mkdir()
        (snap / "telemetry_salt").write_bytes(self._SALT)

        def _link(_source, _dest):
            raise OSError("Invalid cross-device link")

        monkeypatch.setattr(snapshot_mod.os, "link", _link)
        snapshot_mod._do_merge(snap, home, ["security"], allow_unpinned=bool(unpinnable_argv()))
        assert not (home / "telemetry_salt").exists()

    def test_a_failed_close_does_not_abort_merge(self, tmp_path, monkeypatch):
        snap = tmp_path / "snap"
        home = tmp_path / "home"
        snap.mkdir()
        home.mkdir()
        (snap / "telemetry_salt").write_bytes(self._SALT)

        real_close = os.close
        fired = False

        def _close(fdnum):
            nonlocal fired
            real_close(fdnum)
            if fired:
                return
            fired = True
            raise OSError("close: delayed writeback")

        monkeypatch.setattr(snapshot_mod.os, "close", _close)
        snapshot_mod._do_merge(snap, home, ["security"], allow_unpinned=bool(unpinnable_argv()))
        assert not (home / "telemetry_salt").exists()


# ── Same-stamp publishes and a file as the output path ───────────────────────


class TestPublishCollisions:
    def test_two_runs_with_one_stamp_each_publish_a_whole_bundle(self, env, monkeypatch):
        """Two snapshots in the same second each get their own bundle.

        The temp file is unique per run and the final name is claimed with an
        exclusive create, so the second run publishes under a ``-2`` suffix
        instead of renaming over — or renaming away — the first run's work."""
        _, _, _, tmp_path = env
        out = tmp_path / "same-second"

        class _OneSecond:
            @staticmethod
            def now(tz):
                return datetime(2026, 12, 7, 3, 0, 0, tzinfo=tz)

        monkeypatch.setattr(snapshot_mod, "datetime", _OneSecond)
        assert snapshot_main([str(out)] + unpinnable_argv()) == 0
        assert snapshot_main([str(out)] + unpinnable_argv()) == 0

        names = {p.name for p in out.glob("kirocrew-snapshot-*.tar.gz")}
        assert names == {
            "kirocrew-snapshot-20261207T030000Z.tar.gz",
            "kirocrew-snapshot-20261207T030000Z-2.tar.gz",
        }
        for p in out.glob("kirocrew-snapshot-*.tar.gz"):
            with tarfile.open(str(p)) as tar:
                assert any(m.endswith("MANIFEST.json") for m in tar.getnames()), p.name
        assert not list(out.glob(".kirocrew-snapshot-*")), "an in-flight temp survived"

    def test_an_abandoned_empty_reservation_neither_takes_a_keep_slot_nor_is_pruned(
        self, env, monkeypatch
    ):
        """A zero-byte claim left by an unclean death is not a backup: with
        ``--keep 2`` the older REAL bundle survives in its slot, and the claim
        itself is left alone — a live run mid-publish may still own it."""
        _, _, _, tmp_path = env
        out = tmp_path / "retention"
        out.mkdir()
        real_old = out / "kirocrew-snapshot-20201231T000000Z.tar.gz"
        real_old.write_bytes(b"\x1f\x8b" + b"x" * 64)  # an old, non-empty bundle
        reservation = out / "kirocrew-snapshot-20991231T235959Z.tar.gz"
        reservation.touch()  # an abandoned claim, newest by its name stamp

        assert snapshot_main([str(out), "--keep", "2"] + unpinnable_argv()) == 0

        assert real_old.exists(), "retention pruned a restorable bundle in favor of a claim"
        assert reservation.exists(), "retention deleted a claim a live run may own"
        assert reservation.stat().st_size == 0

    def test_retention_never_prunes_a_bundle_stamped_in_its_own_second(self, env, monkeypatch):
        """A same-second run's fresh bundle is not an old backup: with --keep 1,
        pruning it would let the two runs each unlink the other's publish and both
        report success with no backup left. A future stamp is still pruned, so a
        clock set back cannot pin it (test_snapshot_keep_order)."""
        _, _, _, tmp_path = env
        out = tmp_path / "concurrent"
        out.mkdir()
        # The other run's bundles, same second and newer, both data-bearing.
        same_stamp = out / "kirocrew-snapshot-20261214T030000Z-2.tar.gz"
        same_stamp.write_bytes(b"\x1f\x8b" + b"y" * 64)
        newer = out / "kirocrew-snapshot-20991231T235959Z.tar.gz"
        newer.write_bytes(b"\x1f\x8b" + b"z" * 64)
        older = out / "kirocrew-snapshot-20201231T000000Z.tar.gz"
        older.write_bytes(b"\x1f\x8b" + b"w" * 64)

        class _OneSecond:
            @staticmethod
            def now(tz):
                return datetime(2026, 12, 14, 3, 0, 0, tzinfo=tz)

        monkeypatch.setattr(snapshot_mod, "datetime", _OneSecond)
        assert snapshot_main([str(out), "--keep", "1"] + unpinnable_argv()) == 0

        assert same_stamp.exists(), "pruned a same-second concurrent publish"
        assert not newer.exists(), "a future-stamped bundle is pruned as before"
        assert not older.exists(), "the genuinely older backup is what --keep prunes"

    def test_an_output_path_that_is_a_file_is_refused_before_staging(
        self, env, capsys, monkeypatch
    ):
        """A file as the output path is one printed line, not a staged tree
        ending in a FileExistsError traceback."""
        _, _, _, tmp_path = env
        target = tmp_path / "bundle.tar.gz"
        target.write_text("existing file")
        staged: list[int] = []
        monkeypatch.setattr(snapshot_mod, "_build_snapshot", lambda *a, **k: staged.append(1))

        rc = snapshot_main([str(target)] + unpinnable_argv())

        assert rc == 1
        assert "is a file, not a directory" in capsys.readouterr().out
        assert staged == [], "staging ran for a refused output path"
        assert target.read_text() == "existing file"

    def test_an_output_path_it_cannot_search_is_a_permission_refusal(
        self, env, capsys, monkeypatch
    ):
        """Python 3.12's exists() raises on an unsearchable ancestor: one refusal line."""
        _, _, _, tmp_path = env
        target = tmp_path / "locked" / "out"
        real_exists = Path.exists

        def _exists(self, *a, **k):
            if self == target:
                raise PermissionError(13, "Permission denied", str(self))
            return real_exists(self, *a, **k)

        monkeypatch.setattr(Path, "exists", _exists)
        staged: list[int] = []
        monkeypatch.setattr(snapshot_mod, "_build_snapshot", lambda *a, **k: staged.append(1))

        assert snapshot_main([str(target)] + unpinnable_argv()) == 1
        assert "No snapshot was written: permission denied" in capsys.readouterr().out
        assert staged == []
