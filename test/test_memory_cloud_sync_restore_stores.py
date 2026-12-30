"""Offline restore of native Crew memory, including a normal read in a fresh process."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.restore_stores import RestoreStores

pytestmark = pytest.mark.skipif(os.name != "posix", reason="staging checks POSIX owner and mode")

CREATED = "2026-11-07T06:04:03.123456+00:00"
UPDATED = "2026-12-01T01:02:03.456789+00:00"


def _row(label, kind, item_id, title, content, extra, scopes=()):
    return {
        "id": records.remote_id(label, item_id, 0),
        "title": title,
        "content": content,
        "summary": content[:200],
        "status": "active",
        "revision": 8,
        "memoryType": "USER_PREFERENCE" if kind == "preference" else "SEMANTIC",
        "scopes": list(scopes),
        "metadata": {
            "crew.sync": "1",
            "crew.store": label,
            "crew.kind": kind,
            "crew.id": item_id,
            "crew.created_at": CREATED,
            "crew.updated_at": UPDATED,
            **extra,
        },
        # These are service clocks. They do not override either local timestamp.
        "createdAt": "2026-11-09T00:00:00.000Z",
        "updatedAt": "2026-12-02T00:00:00.000Z",
    }


def _fact(label="global", key="user.timezone", raw='"Pacific time"'):
    val = json.loads(raw)
    string = isinstance(val, str)
    return _row(
        label,
        "preference" if key.startswith("pref.") else "fact",
        "fact:" + key,
        key,
        val if string else json.dumps(val, ensure_ascii=False),
        {
            "crew.source": "user_explicit",
            "crew.value": raw,
            "crew.confidence": "0.87",
            **({} if string else {"crew.value_json": "1"}),
        },
    )


def _lesson(label, kind):
    rule = "Run the linter before every push."
    stamp = {"id": "m7", "kind": "member", "name": "Mate"}
    raw = {
        "rule": rule,
        "category": "knowledge",
        "negative": "docs-only changes",
        "repo_scope": "acme/billing",
        "applies": "on_topic" if kind == "finding" else "always",
        "written_by": stamp,
    }
    return _row(
        label,
        kind,
        "lesson:lesson.original42",
        "",
        rule,
        {
            "crew.source": "user_explicit",
            "crew.confidence": "1.0",
            "crew.value": json.dumps(raw),
            "crew.category": "knowledge",
            "negative": raw["negative"],
            "crew.written_by": json.dumps(stamp, sort_keys=True, separators=(",", ":")),
        },
        ["repo:acme/billing"],
    )


def _doc(name):
    if name == "history":
        day = "2026-11-08"
        return _row(
            "global",
            "summary",
            "doc:history." + day,
            day,
            "Activity on Sunday.\n",
            {"crew.created_at": day + "T00:00:00.000Z", "crew.source": "history"},
        )
    return _row(
        "global",
        "document",
        "doc:" + name,
        name,
        "# Notes\r\n\nKeep café open.\n",
        {"crew.created_at": UPDATED, "crew.doc": name},
    )


def _normal_reads(requests):
    """Gateway's global wiring, real resolver and prepared member stores; no network."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.context import ContextBuilder, release_cached_memory_store, reset_memory_caches
    from kiro_crew.execution_context import resolve_member_execution
    from kiro_crew.memory import MemoryStore
    from kiro_crew.memory_provider.builtin import BUILTIN
    from kiro_crew.memory_provider.contract import ProviderScope
    from kiro_crew.vector_memory import VectorMemoryStore

    cfg = KiroCrewConfig.load()
    assert cfg.default_agent == "default" and cfg.agents["default"].memory_store == "default"
    memory = MemoryStore()
    memory.init()
    global_db = VectorMemoryStore(config=cfg)
    global_db.init()
    memory.vector_store = global_db
    reset_memory_caches(memory)
    results = []
    names = set()
    try:
        for label, item_id in requests:
            store, member = "default", None
            if label != "global":
                member = label.split(":", 1)[1]
                execution = resolve_member_execution(cfg, member, validate_memory_files=True)
                store = execution.store.store_id
                assert execution.member_id == member == cfg.memory_stores[store].owner_member_id
                from kiro_crew.agent_files import member_label

                assert member_label(member, cfg.agents[member]) == member
                assert cfg.agents[member].memory_store == store
                names.add(store)
                assert asyncio.run(ContextBuilder.ensure_store(store)).algorithm_version == "v2"
            scope = ProviderScope(store, member, "persistent", "offline-smoke")
            item = BUILTIN.blocking_get(scope, item_id)
            view = ContextBuilder.get_memory_for(memory_store=store)
            if member:
                assert view.read_preferences() == "# Member Preferences\n"
                assert view.read_projects() == "# Member Projects\n"
            vectors = view.vector_store
            assert vectors.algorithm_version == ("v2" if member else "v1")
            raw = None
            if item_id.startswith(("lesson:", "fact:")):
                physical = vectors.get_semantic(item_id.split(":", 1)[1])
                raw = physical["value_json"]
                if member and item_id.startswith("lesson:") and item.scopes:
                    assert item.scopes == ("repo:" + physical["scope"],)
            results.append([store, item.to_wire(), raw])
    finally:
        for name in names:
            release_cached_memory_store(name)
        global_db.close()
    return results


def _read_in_fresh_crew(home, rows):
    requests = [(r["metadata"]["crew.store"], r["metadata"]["crew.id"]) for r in rows]
    # Only this child points at the staged config. No patching of the normal
    # resolver, running operator's settings, provider, or context caches.
    env = {
        **os.environ,
        "KIROCREW_HOME": str(home),
        "HOME": str(home.parent / "reader-home"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())],
        env=env,
        input=json.dumps(requests),
        capture_output=True,
        encoding="utf-8",
        timeout=45,  # flake-ok: a ceiling on one child process; the test never waits it out
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def stage(tmp_path):
    home = tmp_path / "new-home"
    home.mkdir(mode=0o700)
    return home


@pytest.mark.parametrize("native", [{"x": "café\x01b"}, ["café\x01b"]])
def test_scrubbed_structured_fact_round_trips_beside_an_independent_fact(stage, native):
    import io

    from test_memory_cloud_sync_restore import SOURCE, _jsonl

    from kiro_crew.memory_cloud_sync.restore_snapshot import materialize
    from kiro_crew.memory_provider.builtin import _fact_item

    raw = json.dumps(native)
    row = _fact(key="user.second", raw=raw)
    item = _fact_item(
        dict(
            key="user.second",
            value_json=raw,
            source="user_explicit",
            confidence=0.87,
            created_at=CREATED,
            updated_at=UPDATED,
        )
    )
    payload = records.put_input(
        records.namespace_for_instance(SOURCE),
        row["id"],
        "global",
        item.id,
        records.outbound(item, raw),
    )
    row.update(
        content=payload["content"], summary=payload["content"][:200], metadata=payload["metadata"]
    )
    rows = [_fact(), row]
    materialize(io.BytesIO(_jsonl(rows)), SOURCE, stage)
    reads = _read_in_fresh_crew(stage, rows)
    assert reads[0][2] == '"Pacific time"'
    assert json.loads(reads[1][2]) == ({"x": "caféb"} if isinstance(native, dict) else ["caféb"])


def test_normal_provider_reads_three_authorities_and_exact_native_values(stage):
    rows = [
        _fact(),
        _fact("member:mate", raw='"Central time"'),
        _fact("member:mate-2", raw='"UTC"'),
        _fact("global", "pref.layout", '{"custom field" : [0, false, "café"]}'),
        _fact("member:mate", "pref.layout", ' [true, "raw"] '),
        _lesson("member:mate", "rule"),
        _lesson("global", "finding"),
        _doc("preferences"),
        _doc("projects"),
        _doc("history"),
    ]
    rows[1]["metadata"].update(
        {"crew.session_key": "session:billing", "crew.derived_from": "key:user.city"}
    )
    with RestoreStores(stage) as writer:
        for row in rows:
            writer.add(row)
    assert all(p.stat().st_mode & 0o077 == 0 for p in stage.rglob("*"))
    seen = _read_in_fresh_crew(stage, rows)
    assert len({store for store, _, _ in seen[:3]}) == 3
    for row, (_, item, raw) in zip(rows, seen, strict=True):
        meta = row["metadata"]
        assert (
            item["id"],
            item["kind"],
            item["text"],
            item.get("title", ""),
            item.get("scopes", []),
        ) == (meta["crew.id"], meta["crew.kind"], row["content"], row["title"], row["scopes"])
        assert raw == meta.get("crew.value")
        expected_meta = {
            k: v
            for k, v in meta.items()
            if k
            not in {
                "crew.id",
                "crew.kind",
                "crew.sync",
                "crew.store",
                "crew.value",
                "crew.created_at",
                "crew.updated_at",
            }
        }
        assert item["meta"] == expected_meta
        for local_time in ("created_at", "updated_at"):
            assert (
                item[local_time]
                == datetime.fromisoformat(
                    meta["crew." + local_time].replace("Z", "+00:00")
                ).timestamp()
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("content", "edited"),
        ("summary", "Independent note"),
        ("title", "other key"),
        ("scopes", ["repo:private"]),
        ("origin", {"source": "foreign"}),
        ("memoryType", "EPISODIC"),
        ("crew.kind", "preference"),
        ("crew.session_key", "session:billing"),
        ("crew.id", "fact:../escape"),
        ("crew.id", "lesson:user.timezone"),
        ("crew.id", "fact:team.oncall"),  # a key namespace the source home's configuration added
        ("crew.store", "member:../escape"),
        ("crew.store", "member:default"),
        ("crew.store", "member:Mate"),
        ("crew.store", "member:con"),
        ("crew.store", "named:mate"),
        ("crew.store", "member:" + "a" * 81),
        ("crew.value", "not JSON"),
        ("crew.value", '{"k":1,"k":2}'),
        ("crew.value", "1e700"),
        ("crew.value_json", "1"),
        ("crew.confidence", "nan"),
        ("crew.confidence", "1.01"),
        ("crew.updated_at", "2025-12-08T07:00:01Z"),
        ("crew.created_at", "2026-01-01"),
        ("extra_meta", "arbitrary"),
        ("crew.record_meta", '{"valid_until":"2026-11-30"}'),
    ],
)
def test_bad_row_aborts_entire_load(stage, field, value):
    bad = _fact()
    if field.startswith("crew.") or field == "extra_meta":
        bad["metadata"][field] = value
    else:
        bad[field] = value
    with pytest.raises(ValueError):
        with RestoreStores(stage) as writer:
            writer.add(_fact("member:mate"))
            writer.add(bad)
    assert not list(stage.iterdir())


def test_private_documents_history_and_semantic_validity_restore_to_the_member_only(stage):
    from kiro_crew._sqlite_compat import sqlite3

    row = _fact("member:mate")
    row["metadata"]["crew.record_meta"] = json.dumps(
        {"status": "active", "valid_from": "", "valid_until": "2000-03-03T00:00:00Z"}
    )
    row["metadata"]["crew.facets"] = json.dumps(
        {
            "scope": "sample",
            "surface": "slack",
            "crew": "mate",
            "session_key": "",
            "derived_from": "",
        }
    )
    with RestoreStores(stage) as writer:
        writer.add(row)
        for name in ("preferences", "history"):
            doc = _doc(name)
            doc["metadata"]["crew.store"] = "member:mate"
            writer.add(doc)
    config = json.loads((stage / "config.json").read_text())
    directory = stage / "memory_stores" / config["agents"]["mate"]["memory_store"]
    assert not (stage / "workspace" / "memory" / "preferences.md").exists()
    assert (directory / "memory" / "preferences.md").read_bytes() == _doc("preferences")[
        "content"
    ].encode()
    db = sqlite3.connect(directory / "memory.db")
    try:
        assert (
            db.execute("SELECT content FROM memory_history").fetchone()[0]
            == _doc("history")["content"]
        )
        assert (
            db.execute(
                "SELECT valid_until FROM memory_record_meta WHERE record_id=?",
                ("key:user.timezone",),
            )
            .fetchone()[0]
            .startswith("2000-03-03")
        )
        assert db.execute(
            "SELECT scope,surface,crew FROM memory_items WHERE key=?", ("user.timezone",)
        ).fetchone() == ("sample", "slack", "mate")
    finally:
        db.close()


@pytest.mark.parametrize(
    "kind,item_id",
    [
        ("episode", "episode:123"),
        ("rule", "lesson:jsonl.123"),
        ("summary", "doc:history.2026-12-01"),
        ("document", "doc:preferences"),
    ],
)
def test_unsupported_member_files_and_episodes_fail_closed(stage, kind, item_id):
    row = _fact("member:mate")
    row["metadata"].update({"crew.kind": kind, "crew.id": item_id})
    with pytest.raises(ValueError), RestoreStores(stage) as writer:
        writer.add(row)
    assert not list(stage.iterdir())


@pytest.mark.parametrize(
    "field,value",
    [
        ("negative", "except on weekends"),
        ("repo_scope", "../escape"),
        ("category", "other"),
        ("applies", "always"),
        ("future_field", "x"),
        ("written_by", {"id": "fake"}),
    ],
)
def test_lesson_must_reproduce_every_semantic_field(stage, field, value):
    row = _lesson("global", "finding")
    raw = json.loads(row["metadata"]["crew.value"])
    raw[field] = value
    row["metadata"]["crew.value"] = json.dumps(raw)
    with pytest.raises(ValueError), RestoreStores(stage) as writer:
        writer.add(row)


def test_duplicate_in_same_store_poisons_even_if_caught(stage):
    with pytest.raises(ValueError, match="aborted"), RestoreStores(stage) as writer:
        writer.add(_fact())
        other_generation = _fact(raw='"other"')
        other_generation["id"] = records.remote_id("global", "fact:user.timezone", 1)
        with pytest.raises(ValueError, match="Duplicate"):
            writer.add(other_generation)
    assert not list(stage.iterdir())


def test_preexisting_home_symlink_and_config_are_never_followed(stage):
    link = stage.parent / "link"
    link.symlink_to(stage, target_is_directory=True)
    with pytest.raises(ValueError), RestoreStores(link):
        pass
    (stage / "config.json").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError), RestoreStores(stage):
        pass
    assert (stage / "config.json").read_text() == "keep"


def test_nonprivate_home_or_raced_destination_is_refused(stage):
    stage.chmod(0o755)
    with pytest.raises(ValueError), RestoreStores(stage):
        pass
    stage.chmod(0o700)
    with pytest.raises(ValueError), RestoreStores(stage) as writer:
        writer.add(_fact())
        (stage / "memory.db").symlink_to(stage.parent / "outside")
    assert not (stage.parent / "outside").exists()
    assert (stage / "memory.db").is_symlink()


def test_cannot_materialize_the_callers_crew_home(stage, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(stage))
    with pytest.raises(ValueError), RestoreStores(stage):
        pass
    assert not list(stage.iterdir())


def test_error_writing_last_store_removes_earlier_databases(stage, monkeypatch):
    from kiro_crew import vector_memory_member

    def disk_full(*args, **kwargs):
        raise OSError("staging disk full")

    monkeypatch.setattr(vector_memory_member, "create_member_database", disk_full)
    with pytest.raises(OSError, match="disk full"), RestoreStores(stage) as writer:
        for row in (_fact(), _doc("projects"), _fact("member:mate")):
            writer.add(row)
    assert not list(stage.iterdir())


def test_more_history_days_than_one_local_read_returns_are_all_restored(stage):
    """A home prunes old days and the account keeps their records: a year-old Crew restores."""
    from datetime import date, timedelta

    from kiro_crew.memory import MemoryStore

    days = [
        (date(2025, 1, 1) + timedelta(days=n)).isoformat()
        for n in range(MemoryStore._HISTORY_SNAPSHOT_MAX_ENTRIES + 2)
    ]
    with RestoreStores(stage) as writer:
        writer.add(_fact())
        for day in days:
            row = _doc("history")
            row["id"] = records.remote_id("global", "doc:history." + day, 0)
            row["title"] = day
            row["content"] = row["summary"] = f"Activity on {day}.\n"
            row["metadata"]["crew.id"] = "doc:history." + day
            row["metadata"]["crew.created_at"] = day + "T00:00:00.000Z"
            writer.add(row)

    history = stage / "workspace" / "memory" / "history"
    assert sorted(path.stem for path in history.iterdir()) == days
    assert (history / f"{days[0]}.md").read_text(encoding="utf-8") == f"Activity on {days[0]}.\n"
    assert (stage / "memory.db").is_file(), "the facts beside the history are restored too"


@pytest.mark.parametrize("name", ["../2026-01-01", "2026-02-30", "2026-01-01/abc"])
def test_history_never_uses_an_arbitrary_title_as_a_path(stage, name):
    row = _doc("history")
    row["title"] = name
    row["metadata"]["crew.id"] = "doc:history." + name
    with pytest.raises(ValueError), RestoreStores(stage) as writer:
        writer.add(row)


def test_global_does_not_spend_a_private_store_slot(stage):
    with pytest.raises(ValueError, match="aborted"), RestoreStores(stage) as writer:
        writer.add(_fact())
        for n in range(128):
            writer.add(_fact(f"member:m{n}"))
        with pytest.raises(ValueError, match="Too many private stores"):
            writer.add(_fact("member:overflow"))


if __name__ == "__main__":
    print(json.dumps(_normal_reads(json.load(sys.stdin))))
