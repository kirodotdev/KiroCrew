"""Upload and restore the same episode in two independent native stores."""

import asyncio
import json
import os
from io import BytesIO
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 - isolated V1/V2 stores

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.context import ContextBuilder
from kiro_crew.memory_cloud_sync.local import StoreLocal
from kiro_crew.memory_cloud_sync.records import outbound, put_input, remote_id
from kiro_crew.memory_cloud_sync.restore_snapshot import materialize
from kiro_crew.memory_schema import MemoryFacets

pytestmark = pytest.mark.skipif(os.name != "posix", reason="staging checks POSIX owner and mode")


def test_episode_copy_preserves_native_id_scope_and_value(env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        ContextBuilder,
        "get_memory_for",
        staticmethod(
            lambda memory_store=None, **_: SimpleNamespace(
                vector_store=env.tiers[memory_store or ""], markdown_snapshot=lambda: {}
            )
        ),
    )
    monkeypatch.setattr(
        ContextBuilder,
        "get_lessons_for",
        staticmethod(lambda **_: SimpleNamespace(load_all=lambda: [])),
    )
    text = "The synthetic billing job finished before midnight."
    home = tmp_path.parent / (tmp_path.name + "-episode-copy")
    home.mkdir(mode=0o700)
    expected = {}
    rows = []
    for name, label in [("", "global"), ("member-bob", "member:bob")]:
        v = env.tiers[name]
        assert v.write_episodic(
            text,
            conversation_id="conversation",
            tags=["billing", "check"],
            importance=0.7,
            source="user_explicit",
            facets=MemoryFacets(
                scope="acme/billing",
                surface="dashboard",
                crew="bob",
                session_key="different",
                derived_from="reference",
            ),
        )
        # This physically live row is outside its recall-validity interval. Its
        # raw text must round-trip without reactivating it in the new home.
        with v.db:
            v.db.execute(
                "UPDATE memory_record_meta SET valid_until=? WHERE kind='episode'",
                ("2000-01-01T00:00:00.000000+00:00",),
            )
        (item,) = [
            it.item
            for it in asyncio.run(StoreLocal(name, label).items())
            if it.item.kind == "episode"
        ]
        rid = remote_id(label, item.id, 0)
        wire = put_input("CREW-" + "a" * 32, rid, label, item.id, outbound(item))
        physical = dict(
            v.db.execute(
                (
                    "SELECT * FROM memory_items WHERE id=?"
                    if name
                    else "SELECT * FROM episodic_memories WHERE id=?"
                ),
                (item.id.split(":")[1],),
            ).fetchone()
        )
        expected[name] = physical
        rows.append(
            dict(
                id=rid,
                title="",
                summary=text,
                content=text,
                metadata=wire["metadata"],
                memoryType="SEMANTIC",
                scopes=[],
                createdAt=wire["metadata"]["crew.created_at"],
                updatedAt=wire["metadata"]["crew.updated_at"],
                status="active",
                revision=1,
            )
        )
    iid = "a" * 32
    header = dict(
        format="kiro-crew-memory/1",
        instanceId=iid,
        instanceName="Test",
        count=2,
        version="019f0000-0000-7000-8000-000000000010",
        generatedAt="2026-12-18T00:00:00Z",
    )
    materialize(
        BytesIO(("\n".join(json.dumps(r) for r in [header, *rows]) + "\n").encode()), iid, home
    )
    config = json.loads((home / "config.json").read_text())
    for name, old in expected.items():
        path = (
            home / "memory.db"
            if not name
            else home / "memory_stores" / config["agents"]["bob"]["memory_store"] / "memory.db"
        )
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        try:
            sql = (
                "SELECT * FROM memory_items WHERE id=?"
                if name
                else "SELECT * FROM episodic_memories WHERE id=?"
            )
            new = dict(db.execute(sql, (old["id"],)).fetchone())
            keys = ["id", "text", "tags", "importance", "conversation_id"]
            if name:
                keys += [
                    "source",
                    "scope",
                    "surface",
                    "crew",
                    "session_key",
                    "derived_from",
                    "confidence",
                ]
            assert {k: new[k] for k in keys} == {k: old[k] for k in keys}
            assert new["embedding"] is None
            assert (
                db.execute(
                    "SELECT valid_until FROM memory_record_meta WHERE record_id=?", (old["id"],)
                ).fetchone()[0]
                == "2000-01-01T00:00:00.000000+00:00"
            )
        finally:
            db.close()
