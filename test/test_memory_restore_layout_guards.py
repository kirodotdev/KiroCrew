# flake8: noqa: F811 -- imported fixture used in test signatures
"""Local-only generation builder/fence checks; no service, login, or gateway boot."""

from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from member_memory_helpers import env  # noqa: F401 -- function-scoped synthetic data home

from kiro_crew import memory_paths
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.config import loader
from kiro_crew.config.loader_document import try_config_write_lock
from kiro_crew.memory_cloud_sync import restore_layout as layout
from kiro_crew.memory_cloud_sync import restore_live as live
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(os.name != "posix", reason="descriptor-pinned POSIX restore")


def inputs():
    config = live._load_config()
    return config, live._stores(config)


def test_config_and_absent_from_source_member_round_trip(env):
    cfg, stores = inputs()
    digest = layout.fingerprint(cfg, stores)
    stage = env.home / "memory-generation" / "building"
    stage.mkdir(mode=0o700, parents=True)
    from test_memory_cloud_sync_restore_stores import _doc, _fact

    before = (env.home / "config.json").read_bytes()
    rows = live._Rows()
    with rows:
        for row in (_fact(), _fact("member:alice"), _fact("member:carol"), _doc("history")):
            rows.add(row)
    assert layout.build(stage, rows.groups, cfg, stores, expected_fingerprint=digest) == 1
    assert (env.home / "config.json").read_bytes() == before
    staged = (stage / "config.json").read_bytes()
    assert staged == (stage / "config-provenance/endorsed/config.json").read_bytes()
    old, new = json.loads(before), json.loads(staged)
    added = new["agents"].pop("carol")
    new["memory_stores"].pop(added["memory_store"])
    assert new == old
    for name in ("member-alice", "member-bob", added["memory_store"]):
        with closing(sqlite3.connect(stage / "memory_stores" / name / "memory.db")) as db:
            assert list(db.execute("SELECT key FROM semantic_memory")) == (
                [] if name == "member-bob" else [("user.timezone",)]
            )
    with closing(sqlite3.connect(stage / "memory_index.db")) as db:
        paths = {row[0] for row in db.execute("SELECT path FROM memory_fts")}
    assert paths == {
        str(env.home / "memory-generation/active/workspace/memory" / leaf)
        for leaf in ("preferences.md", "projects.md", "history/2026-11-08.md")
    }
    assert (stage / "workspace/memory/projects.md").read_text().startswith("# Active Projects")
    assert (
        stage / "memory_stores/member-bob/memory/projects.md"
    ).read_text() == "# Member Projects\n"
    for tier in env.tiers.values():
        tier.close()
    assert layout.fingerprint(*inputs()) == digest


@pytest.mark.parametrize(
    "change", ["extra file", "fifo", "link", "receipt", "orphan", "pending", "wrong owner"]
)
def test_unsupported_contents_cannot_be_dropped_or_followed(env, change):
    cfg, stores = inputs()
    alice = next(s for s in stores if s.member_id == "alice")
    manual = alice.documents
    manual.mkdir(mode=0o700, exist_ok=True)
    if change == "extra file":
        (manual / "local-notes.txt").write_text("Synthetic private note")
    elif change in ("fifo", "link"):
        leaf = manual / "projects.md"
        leaf.unlink(missing_ok=True)
        if change == "fifo":
            os.mkfifo(leaf)
        else:
            leaf.symlink_to(env.home / "config.json")
    elif change == "receipt":
        with env.tiers[alice.name].db as db:
            db.execute(
                "INSERT INTO memory_consolidations VALUES (?,?,?,?,?,?)",
                ("test", 1, 1, "a", "{}", "now"),
            )
    elif change == "wrong owner":
        with env.tiers[alice.name].db as db:
            db.execute("UPDATE member_database SET member_id='other'")
    elif change == "orphan":
        (env.home / "memory_stores/other").mkdir()
    else:
        path = env.home / "config.json"
        copy = env.home / "config-provenance/endorsed/config.json"
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(path.read_bytes())
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(live.LoadRefused):
        layout.fingerprint(cfg, stores)


def test_sqlite_and_config_writers_must_be_idle(env, monkeypatch):
    cfg, stores = inputs()
    monkeypatch.setattr(memory_paths, "RESTORE_WRITER_PROTOCOL", 1, raising=False)
    for tier in env.tiers.values():
        tier.close()
    with closing(sqlite3.connect(env.home / "memory.db")) as independent:
        independent.execute("BEGIN IMMEDIATE")
        with pytest.raises(live.LoadRefused, match="in_progress"), layout.destination_fence(stores):
            pytest.fail("admitted another SQLite writer")
    with layout.destination_fence(stores):
        for path in (loader.config_path(), loader.config_local_path()):
            with try_config_write_lock(path) as locked:
                assert not locked
        with closing(sqlite3.connect(env.home / "memory.db", timeout=0)) as independent:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                independent.execute("BEGIN IMMEDIATE")
        assert layout.fingerprint(cfg, stores)


def test_opener_waiting_on_retirement_cannot_use_the_old_database(env, monkeypatch):
    _, stores = inputs()
    for tier in env.tiers.values():
        tier.close()
    monkeypatch.setattr(memory_paths, "RESTORE_WRITER_PROTOCOL", 1, raising=False)
    waiting, retired = threading.Event(), threading.Event()

    def check(home):
        assert home == env.home
        if retired.is_set():
            raise memory_paths.RetiredMemoryPath("Retired")

    def open_writer():
        waiting.set()
        with layout.legacy_global_writer(env.home):
            pytest.fail("acknowledged a legacy write after retirement")

    monkeypatch.setattr(memory_paths, "check_generation", check)
    with ThreadPoolExecutor(1) as pool:
        with layout.destination_fence(stores):
            future = pool.submit(open_writer)
            assert waiting.wait(3)
            retired.set()
        with pytest.raises(memory_paths.RetiredMemoryPath):
            future.result(timeout=FALLBACK_TIMEOUT_SECS)


def test_index_with_independent_data_refuses_even_without_a_memory_row(env):
    cfg, stores = inputs()
    with closing(sqlite3.connect(env.home / "memory_index.db")) as db, db:
        db.execute("CREATE TABLE independent(value TEXT)")
        db.execute("INSERT INTO independent VALUES ('Synthetic fixture')")
    with pytest.raises(live.LoadRefused):
        layout.fingerprint(cfg, stores)


def test_generation_does_not_copy_inline_config_credentials(env):
    loader.update_config_locked(
        mutate=lambda doc: {**doc, "fixture": {"clientSecret": "synthetic value"}}
    )
    stage = env.home / "memory-generation" / "building"
    stage.mkdir(mode=0o700, parents=True)
    with pytest.raises(live.LoadRefused):
        layout.build(stage, {}, *inputs())
    assert not list(stage.iterdir())


def test_decoded_document_cannot_escape_the_stage(env):
    from kiro_crew.memory_cloud_sync.restore_stores import _Document

    stage = env.home / "memory-generation" / "building"
    stage.mkdir(mode=0o700, parents=True)
    target = str(env.home / "outside-stage")
    with pytest.raises(live.LoadRefused):
        layout.build(
            stage,
            {"global": {target: _Document(target, "fixture", "2026-01-01T00:00:00+00:00")}},
            *inputs(),
        )
    assert not (env.home / "outside-stage").exists()


def test_boot_refuses_when_the_writer_protocol_is_not_installed(env, monkeypatch):
    monkeypatch.delattr(memory_paths, "RESTORE_WRITER_PROTOCOL", raising=False)
    with (
        pytest.raises(live.LoadRefused, match="unsupported"),
        layout.destination_fence(inputs()[1]),
    ):
        pytest.fail("activation without writer-side guards")


# Same call as the Global gateway's first-boot _auto_migrate_memory, including
# the empty counts. It creates sqlite_sequence as a side effect of the INSERT.
_EMPTY_MIGRATION = (
    "migration",
    "system",
    "auto_migrate",
    None,
    "semantic=0 episodic=0 skipped=0",
    "auto",
)


def test_native_first_boot_audit_receipt_is_bound_and_preserved(env):
    cfg, stores = inputs()
    before = layout.fingerprint(cfg, stores)
    tier = env.tiers[""]
    assert tier._log_event(*_EMPTY_MIGRATION) == 1
    receipt = tuple(tier.db.execute("SELECT * FROM memory_events").fetchone())
    bound = layout.fingerprint(cfg, stores)
    assert before != bound
    stage = env.home / "memory-generation" / "building"
    stage.mkdir(mode=0o700, parents=True)
    assert layout.build(stage, {}, cfg, stores, expected_fingerprint=bound) == 0
    with closing(sqlite3.connect(stage / "memory.db")) as db:
        assert list(db.execute("SELECT * FROM memory_events")) == [receipt]
        assert list(db.execute("SELECT name,seq FROM sqlite_sequence")) == [("memory_events", 1)]
    with tier.db as db:
        db.execute("UPDATE memory_events SET created_at='2000-01-01T00:00:00+00:00'")
    assert layout.fingerprint(cfg, stores) != bound


@pytest.mark.parametrize(
    "change",
    ["nonzero", "duplicate", "sequence", "noninteger sequence", "deleted", "timestamp", "member"],
)
def test_only_the_exact_empty_global_boot_receipt_is_eligible(env, change):
    tier = env.tiers["member-alice" if change == "member" else ""]
    assert tier._log_event(*_EMPTY_MIGRATION) == 1
    with tier.db as db:
        if change == "nonzero":
            db.execute("UPDATE memory_events SET new_value='semantic=1 episodic=0 skipped=0'")
        elif change == "duplicate":
            assert tier._log_event(*_EMPTY_MIGRATION) == 2
        elif change == "sequence":
            db.execute("UPDATE sqlite_sequence SET seq=2 WHERE name='memory_events'")
        elif change == "noninteger sequence":
            db.execute("UPDATE sqlite_sequence SET seq=1.0 WHERE name='memory_events'")
        elif change == "deleted":
            db.execute("DELETE FROM memory_events")
        elif change == "timestamp":
            db.execute("UPDATE memory_events SET created_at='unrecognized data'")
    with pytest.raises(live.LoadRefused, match="not_empty"):
        layout.fingerprint(*inputs())


def test_native_auth_mode_selectors_and_fixed_vault_reference_are_not_credentials():
    from kiro_crew.config.memory_sections import MemoryConfig
    from kiro_crew.config.sections_agent import AgentConfig
    from kiro_crew.config.sections_decisions import DecisionProviderConfig

    layout._refuse_inline_secrets(
        {
            "agent": {"kas_auth": AgentConfig.kas_auth},
            "memory": {
                "ollama_auth": MemoryConfig.ollama_auth,
                "rule_authority_order": MemoryConfig.rule_authority_order,
            },
            "decisions": {"provider": {"api_key": DecisionProviderConfig.api_key}},
        }
    )


@pytest.mark.parametrize(
    "doc",
    [
        {"agent": {"kas_auth": "arbitrary-value"}},
        {"memory": {"ollama_auth": ["none"]}},
        {"decisions": {"provider": {"api_key": "secret://OTHER"}}},
        {"decisions": {"provider": {"api_key": "inline-value"}}},
        {"other": {"api_key": "secret://TYPESAFE_API_KEY"}},
    ],
)
def test_similarly_named_or_shaped_settings_cannot_bypass_secret_refusal(doc):
    with pytest.raises(live.LoadRefused, match="unsupported"):
        layout._refuse_inline_secrets(doc)


def test_native_empty_overlay_stays_unendorsed_in_the_original_home(env, monkeypatch):
    from kiro_crew.config import loosening_provenance as lp
    from kiro_crew.sandbox_precreate import _EMPTY_CEILING_DOCUMENT

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    before = layout.fingerprint(*inputs())
    overlay = env.home / "config.local.json"
    overlay.write_bytes(_EMPTY_CEILING_DOCUMENT)
    bound = layout.fingerprint(*inputs())
    assert bound != before
    stage = env.home / "memory-generation/building"
    stage.mkdir(mode=0o700, parents=True)
    layout.build(stage, {}, *inputs(), expected_fingerprint=bound)
    assert overlay.read_bytes() == _EMPTY_CEILING_DOCUMENT
    assert not (stage / "config.local.json").exists()
    for root in (stage, env.home):
        assert not (root / "config-provenance/endorsed/config.local.json").exists()
    overlay.write_bytes(b'{"memory":{"migrated":true}}\n')
    with pytest.raises(live.LoadRefused, match="unavailable"):
        layout.fingerprint(*inputs())
