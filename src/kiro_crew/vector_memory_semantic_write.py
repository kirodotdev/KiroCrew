"""The semantic write transaction: ``VectorMemoryStore._write_semantic``.

One locked read, conflict policy and upsert: V1 keeps its precedence (a user-explicit value
wins, an automated write needs comparable confidence), V2 keeps a changed automated
assertion as a review proposal unless it is an owner or verified correction, and every write
checks the record revision it was read at. A committed write runs the publication tail in
``vector_memory_runtime.semantic``. A consolidation write joins its caller's transaction
and, when it changes a value, tombstones the member episodes that assert the old one: SQL on
``memory_items``, a relation only the crew lineage has, which the composition contract keeps
out of ``vector_memory_runtime``, so the module lives beside the facade.

Bound on ``VectorMemoryStore`` as ``_write_semantic``; takes the store as ``self``. Store
fields read: ``_db_lock``, ``_lineage``, ``_sem_rel`` and ``_sem_guard``.
"""

from __future__ import annotations

import json
import logging
import math
from decimal import Decimal
from typing import TYPE_CHECKING

from kiro_crew import memory_record_metadata as record_meta
from kiro_crew import memory_schema, memory_v2
from kiro_crew.vector_memory_constants import _MAX_EPISODIC_RETIRED_PER_WRITE
from kiro_crew.vector_memory_runtime import semantic as _semantic

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

# The store's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.vector_memory")

# The V1 conflict rule's gap: a less confident automated write needs a gap under this.
_CONFIDENCE_GAP = Decimal("0.1")


def _less_confident_by_a_tenth(stored: float, incoming: float) -> bool:
    """Whether *incoming* is at least a tenth below *stored*, on the decimals passed.

    The gap is taken on each value's shortest decimal form (0.9, not its binary
    value): on raw floats 0.9 - 0.8 is just under 0.1 and 0.8 - 0.7 just over it,
    so an exact tenth would refuse or overwrite depending on the pair. A value
    with no decimal form (an infinity or NaN) keeps the float comparison.
    """
    if not (math.isfinite(stored) and math.isfinite(incoming)):
        return stored - incoming >= float(_CONFIDENCE_GAP)
    return Decimal(repr(float(stored))) - Decimal(repr(float(incoming))) >= _CONFIDENCE_GAP


def _log_kept_value(key: str, reason: str, event_id: int | None) -> None:
    """Log which ``memory_events`` row holds a refused write, so the lost value can be found.

    The returned reason stays as it is: it reaches API callers and the dashboard.
    """
    if event_id is not None:
        logger.warning(
            "Semantic write for %r kept the stored value: %s; memory_events #%d holds"
            " the stored value, the rejected value and the rejected source",
            key,
            reason,
            event_id,
        )


def _write_semantic(
    self: VectorMemoryStore,
    key: str,
    value_json: str,
    confidence: float,
    source: str,
    *,
    metadata: dict | None = None,
    expected_revision: int | None = None,
    correction: record_meta.CorrectionEvidence | None = None,
    _consolidation: bool = False,
    _reaffirmed: list[str] | None = None,
    defer_embedding: bool = False,
    embedding: list[float] | None = None,
    embedding_resolved: bool = False,
    embedding_generation: int | None = None,
    retirement_embedding: list[float] | None = None,
    retirement_embedding_resolved: bool = False,
    retirement_value_json: str | None = None,
    _proposals: list[tuple[int, bool]] | None = None,
) -> str | None:
    """Retain V1 conflict scoring; propose inferred changes in private V2.

    A write kept as a review proposal appends ``(proposal id, the row is removed)``
    to *_proposals*, so a caller can report it without reading the returned reason.

    ``defer_embedding`` skips BOTH blocking embeds this write can reach — the
    value's own vector and the similarity arm of the stale-episodic retirement
    — leaving each of them in the state it already reaches when the embedder
    answers ``None``: a NULL vector for the repair sweep, and a retirement
    that matches on text alone.
    """

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _now_iso = vm._now_iso
    sqlite3 = vm.sqlite3

    private_policy = self.algorithm_version == "v2"
    with self._db_lock:
        if not _consolidation:
            self.db.execute("BEGIN IMMEDIATE")
        try:
            existing = self.db.execute(
                "SELECT * FROM semantic_memory WHERE key = ?", (key,)
            ).fetchone()
            if not private_policy and existing and not existing["is_deleted"]:
                reason = None
                old_conf = existing["confidence"]
                if source != "user_explicit":
                    if _semantic._is_degenerate_value_json(existing["value_json"]):
                        # Neither precedence rule has content to protect here, and
                        # refusing is what makes such a row permanent: the automated
                        # writer this branch turns away is the only writer that would
                        # ever repair it.
                        logger.info(
                            "Semantic repair: replacing degenerate value for %r from %s",
                            key,
                            source,
                        )
                    elif existing["source"] == "user_explicit":
                        reason = (
                            "Existing entry set by user cannot be overwritten by automated source"
                        )
                    elif _less_confident_by_a_tenth(old_conf, confidence):
                        reason = f"Existing entry has higher confidence ({old_conf:.2f} vs {confidence:.2f})"
                if reason:
                    self.db.rollback()
                    event_id = self._log_event(
                        "conflict_skip",
                        "semantic",
                        key,
                        existing["value_json"],
                        value_json,
                        source,
                    )
                    _log_kept_value(key, reason, event_id)
                    return reason
            before = dict(existing) if existing is not None else None
            kind = "directive" if key.startswith("lesson.") else "fact"
            current = record_meta.get_record_metadata(self.db, f"key:{key}")
            if expected_revision is not None and expected_revision != current.get("revision", 0):
                if _consolidation:
                    if (
                        existing is not None
                        and not existing["is_deleted"]
                        and existing["source"] == source
                        and _semantic._json_value_equal(existing["value_json"], value_json)
                    ):
                        # The row holds this value from this session's consolidation, and
                        # one pass of a session runs at a time (its lease), so an earlier
                        # item of this span wrote it. This copy is skipped whole, that
                        # item's value and metadata standing, rather than failing the
                        # span. Any other change since the snapshot fails it.
                        return "Memory already holds this value"
                    raise ValueError("Memory changed since extraction")
                self.db.rollback()
                return "Memory changed since it was read; reload before correcting"
            verified = bool(
                isinstance(correction, record_meta.CorrectionEvidence)
                and existing is not None
                and not existing["is_deleted"]
                and correction.key == key
                and correction.old_value_json == existing["value_json"]
                and correction.new_value_json == value_json
                and correction.revision == current.get("revision")
            )
            if verified and correction is not None:
                metadata = {
                    **(metadata or {}),
                    "source_ref": correction.source_ref,
                    "observed_at": correction.observed_at,
                }
            non_provenance_metadata = (
                {
                    field: value
                    for field, value in metadata.items()
                    if field not in record_meta._PROPOSAL_PROVENANCE
                }
                if metadata
                else None
            )
            metadata_changed = bool(
                existing
                and non_provenance_metadata
                and any(
                    current.get(field, "") != value
                    for field, value in non_provenance_metadata.items()
                )
            )
            changed = bool(
                existing
                and (
                    not _semantic._json_value_equal(existing["value_json"], value_json)
                    or existing["is_deleted"]
                )
            )
            if (
                (private_policy or (existing and existing["is_deleted"]))
                and (changed or metadata_changed)
                and source != "user_explicit"
                and not verified
            ):
                proposal = dict(
                    before or {},
                    value_json=value_json,
                    confidence=confidence,
                    source=source,
                    is_deleted=0,
                )
                proposal_id = record_meta.propose_conflict(
                    self.db,
                    kind=kind,
                    record_id=key,
                    before=before or {},
                    after=proposal,
                    source=source,
                    metadata=metadata,
                )
                if not _consolidation:
                    self.db.commit()
                if _proposals is not None:
                    _proposals.append((proposal_id, bool(existing and existing["is_deleted"])))
                reason = f"Conflicting update saved for review (proposal {proposal_id}); current fact retained"
                if not _consolidation:
                    event_id = self._log_event(
                        "conflict_skip",
                        "semantic",
                        key,
                        existing["value_json"],
                        value_json,
                        source,
                    )
                    _log_kept_value(key, reason, event_id)
                return reason
            if private_policy and existing and not changed and source != "user_explicit":
                # A model reaffirming an owner fact must not erase its origin
                # or bump the revision (which would make pending proposals stale).
                if non_provenance_metadata:
                    self._record_mutation(
                        kind,
                        key,
                        before,
                        source,
                        metadata=non_provenance_metadata,
                        operation="observe",
                    )
                if not _consolidation:
                    self.db.commit()
                if _reaffirmed is not None:
                    _reaffirmed.append(key)
                return None
            now = _now_iso()
            self.db.execute(
                memory_schema.semantic_upsert(self._lineage),
                memory_schema.semantic_upsert_params(
                    self._lineage, key, value_json, confidence, source, now
                ),
            )
            if metadata and metadata.get("status") in {"superseded", "expired", "forgotten"}:
                self.db.execute(
                    f"UPDATE {self._sem_rel} SET is_deleted=1 WHERE key=?{self._sem_guard}",
                    (key,),
                )
            self._record_mutation(
                kind,
                key,
                before,
                source,
                metadata=metadata,
                operation="update" if existing else "create",
                new_value=bool(
                    existing and not _semantic._json_value_equal(existing["value_json"], value_json)
                ),
            )
            if private_policy:
                self.db.execute(
                    "INSERT INTO memory_events (event_type,memory_type,memory_key,old_value,"
                    "new_value,source,created_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        "update" if existing else "create",
                        "semantic",
                        key,
                        existing["value_json"] if existing else None,
                        value_json,
                        source,
                        now,
                    ),
                )
            # Bring the resident scoring set up to date for BOTH paths: the
            # semantic row was applied to this connection above, so the
            # cache is stale even when the commit is deferred to the
            # consolidation caller. An own-connection commit does not move
            # data_version, so without this a consolidation would hide its
            # new facts from recall until an unrelated write or a restart.
            # The commit itself stays deferred for consolidation batches.
            self._invalidate_semantic_scoring(key)
            if not _consolidation:
                self.db.commit()
        except (ValueError, sqlite3.IntegrityError) as exc:
            if _consolidation:
                raise
            self.db.rollback()
            return str(exc)
        except Exception:
            self.db.rollback()
            raise

    if _consolidation:
        if (
            existing
            and not existing["is_deleted"]
            and not _semantic._json_value_equal(existing["value_json"], value_json)
        ):
            old_text = json.loads(existing["value_json"])
            if isinstance(old_text, str) and len(old_text) >= 3:
                with self._db_lock:
                    retired = 0
                    # The scan reads only the text the predicate checks. The full row,
                    # embedding included, is the before-image and is read per match,
                    # before its UPDATE.
                    for match in self.db.execute(
                        "SELECT id, text FROM episodic_memories WHERE is_deleted=0 "
                        "ORDER BY created_at DESC,id"
                    ).fetchall():
                        if not memory_v2.superseded_value_is_asserted(match["text"], key, old_text):
                            continue
                        row = self.db.execute(
                            "SELECT * FROM episodic_memories WHERE id=?", (match["id"],)
                        ).fetchone()
                        self.db.execute(
                            "UPDATE memory_items SET is_deleted=1 WHERE id=?", (row["id"],)
                        )
                        self._record_mutation(
                            "episode",
                            row["id"],
                            dict(row),
                            source,
                            metadata={"status": "superseded"},
                            operation="supersede",
                        )
                        self.db.execute(
                            "INSERT INTO memory_events (event_type,memory_type,memory_key,old_value,"
                            "new_value,source,created_at) VALUES (?,?,?,?,?,?,?)",
                            (
                                "conflict_retire",
                                "episodic",
                                row["id"],
                                row["text"][:200],
                                key,
                                "semantic_update",
                                _now_iso(),
                            ),
                        )
                        retired += 1
                        if retired >= _MAX_EPISODIC_RETIRED_PER_WRITE:
                            break
        return None

    _semantic.publish_committed_write(
        self,
        key,
        value_json,
        source,
        existing,
        private_policy=private_policy,
        defer_embedding=defer_embedding,
        embedding=embedding,
        embedding_resolved=embedding_resolved,
        embedding_generation=embedding_generation,
        retirement_embedding=retirement_embedding,
        retirement_embedding_resolved=retirement_embedding_resolved,
        retirement_value_json=retirement_value_json,
    )
    return None
