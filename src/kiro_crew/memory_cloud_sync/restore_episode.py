"""The native fields of an active episode that travels in a Crew snapshot.

The data is never used as a path, principal or policy. Preserve the local UUID,
conversation, tags, source, importance, timestamps and (for V2) filter axes.
Embeddings are deliberately absent: a fresh local store computes its own.
"""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from typing import Any

from kiro_crew import memory_record_metadata, memory_schema
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_cloud_sync import kinds

NATIVE_EPISODE_FIELDS = (
    "conversation_id",
    "scope",
    "surface",
    "crew",
    "session_key",
    "derived_from",
    "confidence",
)


@dataclass(frozen=True)
class Episode:
    id: str
    text: str
    conversation: str | None
    tags: str
    importance: float
    source: str
    confidence: float
    created: str
    updated: str
    facets: memory_schema.MemoryFacets
    record_meta: dict[str, str]

    def insert(self, db: sqlite3.Connection, lineage: str) -> None:
        params = memory_schema.episodic_insert_params(
            lineage,
            self.id,
            self.conversation,
            self.text,
            None,
            self.tags,
            self.importance,
            self.created,
            self.source,
        )
        db.execute(memory_schema.episodic_insert(lineage), params)
        if lineage == memory_schema.LINEAGE_CREW:
            db.execute(
                "UPDATE memory_items SET updated_at=?, confidence=? WHERE id=? AND kind='episode'",
                (self.updated, self.confidence, self.id),
            )
            if not self.facets.is_empty():
                db.execute(
                    memory_schema.FACET_STAMP_SQL,
                    memory_schema.facet_stamp_params(self.id, self.facets),
                )
        row = db.execute("SELECT * FROM episodic_memories WHERE id=?", (self.id,)).fetchone()
        memory_record_metadata.sync_record(
            db,
            kind="episode",
            record_id=self.id,
            before=None,
            after=dict(row),
            source=self.source,
            now=self.updated,
            operation="restore",
            metadata=self.record_meta,
        )


def episode_from_record(
    row: dict, meta: dict, created: str, updated: str, envelope: set[str]
) -> Episode:
    def require(ok: bool) -> None:
        if not ok:
            raise ValueError("Unrepresentable native episode")

    private = meta["crew.store"] != "global"
    native: dict[str, Any] = json.loads(meta.get("crew.episode", "{}"))
    require(isinstance(native, dict) and not native.keys() - set(NATIVE_EPISODE_FIELDS))
    allowed = {
        "crew.source",
        "crew.session_key",
        "crew.derived_from",
        "crew.tags",
        "crew.importance",
        "crew.episode",
        "crew.record_meta",
    }
    require(
        not meta.keys() - allowed - envelope
        and not row["title"]
        and not row["scopes"]
        and created <= updated
    )
    uid = kinds.EPISODE.key(meta["crew.id"])
    require(str(uuid.UUID(uid)) == uid and 10 <= len(row["content"]) <= 2000)
    tags = json.loads(meta.get("crew.tags", "[]"))
    require(
        isinstance(tags, list)
        and len(tags) <= 10
        and all(isinstance(t, str) and 0 < len(t) <= 50 for t in tags)
    )
    weight = float(meta["crew.importance"])
    conf = float(native.get("confidence", 0.5))
    require(math.isfinite(weight) and 0 <= weight <= 1 and math.isfinite(conf) and 0 <= conf <= 1)
    if not private:
        require(
            not meta.get("crew.source") and not meta.get("crew.derived_from") and created == updated
        )
    # A pre-extension V1 row used crew.session_key for its conversation id. Never
    # guess for a private row where conversation_id and the separate facet can differ.
    if private and not native and meta.get("crew.session_key"):
        raise ValueError("Ambiguous legacy episode provenance")
    conversation = native.get("conversation_id", None if private else meta.get("crew.session_key"))
    require(conversation is None or isinstance(conversation, str))
    axes = {
        k: native.get(k, "") for k in ("scope", "surface", "crew", "session_key", "derived_from")
    }
    require(all(isinstance(v, str) for v in axes.values()) and (private or not any(axes.values())))
    if private:
        require(
            meta.get("crew.session_key", "") == (axes["session_key"] or conversation or "")
            and meta.get("crew.derived_from", "") == axes["derived_from"]
        )
    else:
        require(meta.get("crew.session_key", "") == (conversation or ""))
    source = meta.get("crew.source", "")
    require(not private or bool(source) and source.isprintable())
    # A missing sidecar is ambiguous: do not convert a locally expired episode
    # into an eligible one. Let the native metadata validator check the interval.
    proof = json.loads(meta["crew.record_meta"])
    require(
        isinstance(proof, dict)
        and all(isinstance(proof.get(k), str) for k in ("status", "valid_from", "valid_until"))
    )
    record_meta = memory_record_metadata.normalize_metadata(proof)
    return Episode(
        uid,
        row["content"],
        conversation,
        json.dumps(tags),
        weight,
        source,
        conf,
        created,
        updated,
        memory_schema.MemoryFacets(**axes),
        record_meta,
    )


def local_episodes(vectors: Any, ids: tuple[str, ...]) -> dict[str, Any]:
    """Project each row from a single read, preserving distinct conversation and facet ids."""
    from dataclasses import replace

    from kiro_crew.memory_provider.builtin import _episode_item, _timestamp

    private = vectors.algorithm_version == "v2"
    if private:
        sql = (
            "SELECT id, text, tags, importance, source, conversation_id, confidence, scope, surface, crew, "
            "session_key, derived_from, created_at, updated_at FROM memory_items WHERE kind='episode' AND is_deleted=0"
        )
    else:
        sql = "SELECT id, text, tags, importance, conversation_id, created_at FROM episodic_memories WHERE is_deleted=0"
    policy_fields = memory_record_metadata._FIELDS
    # All selected fields come from the local schema, never from a snapshot.
    projection = ",".join(policy_fields)
    placeholders = ",".join("?" for _ in ids)
    policies = {
        r["record_id"]: {key: r[key] for key in policy_fields}
        for r in vectors._fetch_all_locked(
            f"SELECT record_id,{projection} FROM memory_record_meta WHERE kind='episode' "
            f"AND record_id IN ({placeholders})",
            ids,
        )
    }
    found = {}
    for record in vectors._fetch_all_locked(f"{sql} AND id IN ({placeholders})", ids):
        row = dict(record)
        item = _episode_item(row)
        native = {key: row[key] for key in NATIVE_EPISODE_FIELDS if key in row}
        policy = policies.get(row["id"])
        if policy is None:
            # Older rows without a proven validity state are not safe to restore.
            # Leave them marked by the absence of crew.record_meta, never a made-up active flag.
            proof = {}
        else:
            proof = {
                "crew.record_meta": json.dumps(policy, ensure_ascii=False, separators=(",", ":"))
            }
        found[item.id] = replace(
            item,
            meta={
                **item.meta,
                **proof,
                "crew.episode": json.dumps(
                    native, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ),
            },
            updated_at=_timestamp(row.get("updated_at")) if private else item.updated_at,
        )
    return found
