"""The ``kirocrew knowledge`` and ``kirocrew consolidate`` handlers.

``kiro_crew.cli.main`` dispatches these two "Memory and knowledge" commands itself:
``_knowledge`` runs ``knowledge dedup`` and the read-only ``knowledge stats``
(``_knowledge_stats``), and ``_consolidate_cmd`` forces history consolidation for one session
or for every session with unconsolidated messages.

Split out of ``kiro_crew.cli``, which stays the import path and the patch target: every name
here is reached as ``kiro_crew.cli.<name>``, and a patch through that facade reaches this
module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time

from kiro_crew.config import KiroCrewConfig, config_dir
from kiro_crew.config.loader import build_provider_factory
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.history_consolidation import _lease_holder_is_live
from kiro_crew.knowledge import store as knowledge_store
from kiro_crew.knowledge.dedup import dedup_sweep
from kiro_crew.knowledge.store import KnowledgeStore
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.tables import display_width
from kiro_crew.sel import sel
from kiro_crew.session import SessionManager
from kiro_crew.skills import SkillsLoader
from kiro_crew.terminal_safe import safe_terminal_line

# The facade's logger, by name: records from here carry ``kiro_crew.cli``.
logger = logging.getLogger("kiro_crew.cli")

# How often ``kirocrew consolidate`` re-reads a peer's consolidation lease while it
# waits for that process to finish the session.
_PEER_LEASE_POLL_SECS = 1.0


def _knowledge_stats(args) -> int:
    """``kirocrew knowledge stats [--json]`` -- read-only counts, no repair verb.

    Returns a process exit code: 0 on success, 1 when the library is not
    configured, its schema is behind this build or SQLite reports the file
    damaged -- each prints an error, so a bare 0 there would read as success to a
    script (`kirocrew knowledge stats && …`) that then acts on empty output.
    """

    db_path = config_dir() / "workspace" / "knowledge" / "knowledge.db"
    as_json = bool(getattr(args, "json", False))
    if not db_path.exists():
        sel().log_tool_invocation(
            session_key="cli", source="cli", tool_name="knowledge_stats", outcome="not_configured"
        )
        if as_json:
            print(json.dumps({"error": "not_configured"}))
        else:
            print("Knowledge Library is not configured (no knowledge.db). Ingest documents first.")
        return 1
    # Read-only means the FILE is opened read-only. A normal open runs the
    # schema migration, whose orphan sweep takes the writer lock and deletes
    # itemless source rows -- a write this verb must not make. The trade is
    # that a library behind this schema is reported, not repaired here.
    store = KnowledgeStore.open_read_only(str(db_path))
    try:
        stats = store.aggregate_stats()
    except knowledge_store.sqlite3.OperationalError as exc:
        if "no such" not in str(exc):
            raise
        sel().log_tool_invocation(
            session_key="cli", source="cli", tool_name="knowledge_stats", outcome="schema_behind"
        )
        if as_json:
            print(json.dumps({"error": "schema_behind", "detail": str(exc)}))
        else:
            print(
                f"Knowledge database is behind this schema ({exc}). Stats opens it "
                "read-only and does not migrate; start the gateway or run "
                "`kirocrew knowledge dedup --apply` once to migrate it, then retry."
            )
        return 1
    except knowledge_store.sqlite3.DatabaseError as exc:
        if not knowledge_store.is_damaged_database_error(exc):
            raise
        sel().log_tool_invocation(
            session_key="cli", source="cli", tool_name="knowledge_stats", outcome="damaged"
        )
        if as_json:
            print(json.dumps({"error": "damaged", "detail": str(exc)}))
        else:
            print(
                f"Knowledge database {db_path} is damaged ({exc}). To start an empty library, "
                "stop the gateway, copy that file and any -wal, -shm or -journal file beside it "
                "somewhere safe, rename them (for example to knowledge.db.corrupt), restart, and "
                "add your sources again."
            )
        return 1
    finally:
        store.db.close()
    sel().log_tool_invocation(
        session_key="cli",
        source="cli",
        tool_name="knowledge_stats",
        outcome="success",
        metadata={"sources": stats.sources, "documents": stats.documents, "items": stats.items},
    )
    if as_json:
        print(
            json.dumps(
                {
                    "sources": stats.sources,
                    "documents": stats.documents,
                    "items": stats.items,
                    "per_source": [
                        {
                            "id": s.source_id,
                            "name": s.name,
                            "documents": s.documents,
                            "items": s.items,
                        }
                        for s in stats.per_source
                    ],
                },
                indent=2,
            )
        )
        return 0
    print(
        f"Knowledge Library: {stats.sources} source(s), "
        f"{stats.documents} document(s), {stats.items} item(s)"
    )
    if not stats.per_source:
        return 0
    # Width from the data, so a long source name does not wrap the count columns,
    # measured in display columns so a CJK or accented name keeps them aligned.
    name_width = max(display_width("SOURCE"), *(display_width(s.name) for s in stats.per_source))
    header_pad = " " * (name_width - display_width("SOURCE"))
    print(f"\n  SOURCE{header_pad}  {'DOCS':>6}  {'ITEMS':>6}")
    for s in stats.per_source:
        name_pad = " " * (name_width - display_width(s.name))
        print(f"  {s.name}{name_pad}  {s.documents:>6}  {s.items:>6}")
    return 0


def _knowledge(args) -> int:
    """``kirocrew knowledge dedup|stats`` -- duplicate collapse and read-only counts.

    Returns a process exit code: 0 on success, 1 on an error the command printed
    (a library that is not configured, whose schema is behind this build or that
    SQLite reports damaged), 2 for an unknown sub-action, so a script can tell a
    failed read from an empty one.
    """
    action = getattr(args, "knowledge_action", None)
    if action == "stats":
        return _knowledge_stats(args)
    if action != "dedup":
        print("Usage: kirocrew knowledge dedup [--apply] | kirocrew knowledge stats [--json]")
        return 2
    apply = bool(getattr(args, "apply", False))
    db_path = config_dir() / "workspace" / "knowledge" / "knowledge.db"
    if not db_path.exists():
        sel().log_tool_invocation(
            session_key="cli", source="cli", tool_name="knowledge_dedup", outcome="not_configured"
        )
        print("Knowledge Library is not configured (no knowledge.db). Ingest documents first.")
        return 1
    if apply and (wait := knowledge_store.waits_for_restart(str(db_path))):
        sel().log_tool_invocation(
            session_key="cli",
            source="cli",
            tool_name="knowledge_dedup",
            outcome="waits_for_restart",
        )
        print(f"Nothing was deleted: {wait}")
        return 1
    store: KnowledgeStore | None = None
    try:
        if apply:
            store = KnowledgeStore(str(db_path))
        else:
            # The dry run promises "no changes", and an ordinary open breaks that
            # promise before the sweep starts: the constructor runs the schema
            # migration, whose orphan reap deletes itemless source rows. So the
            # preview opens the file read-only (SQLite mode=ro) and only --apply
            # takes the migrating, writing open.
            store = KnowledgeStore.open_read_only(str(db_path))
        results = dedup_sweep(store, apply=apply)
    except knowledge_store.sqlite3.OperationalError as exc:
        if apply or "no such" not in str(exc):
            raise
        sel().log_tool_invocation(
            session_key="cli", source="cli", tool_name="knowledge_dedup", outcome="schema_behind"
        )
        print(
            f"Knowledge database is behind this schema ({exc}). The dry run opens it "
            "read-only and does not migrate; start the gateway or run "
            "`kirocrew knowledge dedup --apply` once to migrate it, then retry."
        )
        return 1
    except knowledge_store.sqlite3.DatabaseError as exc:
        if not knowledge_store.is_damaged_database_error(exc):
            raise
        sel().log_tool_invocation(
            session_key="cli", source="cli", tool_name="knowledge_dedup", outcome="damaged"
        )
        print(
            f"Knowledge database {db_path} is damaged ({exc}). To start an empty library, "
            "stop the gateway, copy that file and any -wal, -shm or -journal file beside it "
            "somewhere safe, rename them (for example to knowledge.db.corrupt), restart, and "
            "add your sources again."
        )
        return 1
    finally:
        if store is not None:
            store.close()
    sel().log_tool_invocation(
        session_key="cli",
        source="cli",
        tool_name="knowledge_dedup",
        outcome="applied" if apply else "preview",
        metadata={"duplicate_count": len(results), "apply": apply},
    )
    mode = "APPLIED" if apply else "DRY RUN -- no changes; pass --apply to delete"
    if not results:
        print(f"[{mode}] No cross-source duplicate documents found.")
        return 0
    verb = "Deleted" if apply else "Would delete"
    print(f"[{mode}] {len(results)} duplicate document(s):\n")
    # A stored file name can carry terminal control codes, so each printed value
    # is confined to one line with none live.
    for r in results:
        loser, winner = safe_terminal_line(str(r["loser"])), safe_terminal_line(str(r["winner"]))
        print(f"  {verb}: {loser}  ({r['items_deleted']} chunks)")
        print(f"      keep: {winner}   [{safe_terminal_line(str(r['reason']))}]")
    return 0


def _consolidate_cmd(args) -> None:
    """Force history consolidation (and auto-skill extraction) for sessions."""

    cfg = KiroCrewConfig.load()
    conv_log = ConversationLog()
    conv_log.init()

    session_key = args.session_key
    consolidate_all = getattr(args, "consolidate_all", False)

    if not session_key and not consolidate_all:
        # List path — lightweight, no heavy machinery needed
        found = []
        for f in conv_log._dir.glob("*.jsonl"):
            key = f.stem
            count = conv_log.unconsolidated_count(key)
            if count > 0:
                found.append((key, count))
        if not found:
            print("No sessions with unconsolidated messages.")
            return
        print(f"Sessions with unconsolidated messages ({len(found)}):\n")
        for key, count in sorted(found, key=lambda x: -x[1]):
            print(f"  {key}  ({count} messages)")
        print("\nRun with a session key or --all to consolidate.")
        return

    # Heavy machinery only for actual consolidation
    mem = MemoryStore()
    mem.init()
    skills = SkillsLoader()
    from kiro_crew.embeddings import make_sync_embed_fn, model_file_present, ollama_backend_selected

    # Local, like the import above: the one helper consolidate_now's own
    # sensitive-session skip uses, kept off the cli facade's served names.
    from kiro_crew.history import _session_touched_sensitive
    from kiro_crew.history_consolidation import _rotated_session_touched_sensitive
    from kiro_crew.vector_memory import VectorMemoryStore

    cfg = KiroCrewConfig.load()
    sessions = SessionManager(cfg, provider_factory=build_provider_factory(cfg))

    # Without a vector store a pass drops the lessons and structured facts it
    # extracts, so hand it the default one, and the migrated flag, as the gateway
    # does. Embeddings are wired like a named store's: no download is started, and
    # the store itself embeds nothing into a vector space another model built.
    vector_memory = VectorMemoryStore(embedding_dim=cfg.memory.embedding_dim, config=cfg)
    try:
        vector_memory.init()
    except Exception as exc:
        from kiro_crew.memory_startup import exit_if_memory_db_damaged

        exit_if_memory_db_damaged(vector_memory._db_path, exc)
        raise
    vector_memory.embed_fn_factory = make_sync_embed_fn
    if model_file_present() or ollama_backend_selected():
        vector_memory.embed_fn = make_sync_embed_fn()
    consolidator = HistoryConsolidator(
        log=conv_log,
        memory=mem,
        sessions=sessions,
        vector_store=vector_memory,
        migrated=cfg.memory.migrated,
        skills_loader=skills,
        auto_skills_enabled=cfg.skills.auto_create_from_sessions,
        auto_refine_enabled=cfg.skills.auto_refine_on_deviation,
        auto_min_tool_calls=cfg.skills.auto_min_tool_calls,
        auto_similarity_threshold=cfg.skills.auto_similarity_threshold,
        approval_required=cfg.skills.approval_required,
        max_auto_skills=cfg.skills.max_auto_skills,
        stale_after_days=cfg.skills.stale_after_days,
        archive_after_days=cfg.skills.archive_after_days,
        generate_scripts=cfg.skills.generate_scripts,
        judge_model=cfg.skills.judge_model,
    )

    async def _await_peer_consolidation(key: str) -> bool:
        """Wait while another process holds *key*'s consolidation lease.

        True when one did. The lease's own liveness test bounds the wait: a holder
        that dies or stops renewing reads as free.
        """

        def _held() -> bool:
            meta = conv_log.get_metadata(key)
            return isinstance(meta, dict) and _lease_holder_is_live(meta, now=time.monotonic())

        if not await asyncio.to_thread(_held):
            return False
        print(
            f"  {key}: another Kiro Crew process is consolidating this session, "
            "waiting for it to finish...",
            flush=True,
        )
        while await asyncio.to_thread(_held):
            await asyncio.sleep(_PEER_LEASE_POLL_SECS)
        return True

    async def _run(keys: list[str]) -> int:
        # Keys that did not finish. Each one gets a single stderr line naming
        # the key and the outcome (an exception's type, never its message, which
        # can carry transcript text), and any one of them makes the command exit 1.
        unfinished = 0
        for key in keys:
            try:
                sel().log_api_access(
                    caller="cli",
                    operation="consolidate",
                    outcome="allowed",
                    source="cli",
                    resources=key,
                )
                # Transcript reads go to a worker thread, as in consolidate_now: on
                # the loop their retry over a transient OSError cannot pause.
                count = await asyncio.to_thread(conv_log.unconsolidated_count, key)
                if count < 1:
                    print(f"  {key}: no unconsolidated messages, skipping")
                    continue
                # Flushed so a stderr outcome line lands after it in a combined log.
                print(f"  {key}: consolidating {count} messages...", flush=True)
                refused = not await consolidator.consolidate_now(key)
                drained_by_peer = False
                while refused:
                    # A refused pass is often a peer (the dashboard, another
                    # consolidate run) holding the session's lease. Wait it out
                    # and read the transcript again: when the peer drained it,
                    # there is nothing left to retry. Each retry follows a peer
                    # that held the lease, so it can lose to the next one too.
                    peer = await _await_peer_consolidation(key)
                    left = await asyncio.to_thread(conv_log.unconsolidated_count, key)
                    if left < 1:
                        drained_by_peer = True
                        break
                    if not peer:
                        break
                    refused = not await consolidator.consolidate_now(key)
                if drained_by_peer:
                    print(f"  {key}: consolidated by another Kiro Crew process, nothing left to do")
                    continue
                if refused:
                    print(f"  {key}: no completed pass recorded", file=sys.stderr)
                    unfinished += 1
                    continue
                # consolidate_now drains the tail over as many bounded passes as
                # it takes, but it can stop short — a backoff armed part-way
                # through, or a span it could not advance over. Report what the
                # transcript says rather than the call's success flag: this
                # process exits here, with no idle sweep behind it to finish a
                # remainder, so a bare "done" would be the last word on messages
                # nothing has read.
                left = await asyncio.to_thread(conv_log.unconsolidated_count, key)
                if left and (
                    _session_touched_sensitive(
                        await asyncio.to_thread(conv_log._read_messages, key)
                    )
                    or await asyncio.to_thread(_rotated_session_touched_sensitive, conv_log, key)
                ):
                    # consolidate_now skips a sensitive session on purpose (before
                    # the first pass, or once it turns sensitive mid-drain) and
                    # returns True. That is a skip, not a stalled drain: rerunning
                    # never changes it, so it must not fail the command.
                    print(f"  {key}: sensitive session, skipping ({left} message(s) left)")
                elif left:
                    print(
                        f"  {key}: partially consolidated, {left} message(s) remain",
                        file=sys.stderr,
                    )
                    unfinished += 1
                else:
                    print(f"  {key}: done ✓")
            except Exception as exc:
                logger.debug("consolidate (or SEL) failed for %s", key, exc_info=True)
                print(f"  {key}: failed ({type(exc).__name__})", file=sys.stderr)
                unfinished += 1
        return unfinished

    # Closing empties the store's -wal, which its connection leaves behind otherwise.
    try:
        if consolidate_all:
            keys = [
                f.stem
                for f in conv_log._dir.glob("*.jsonl")
                if conv_log.unconsolidated_count(f.stem) > 0
            ]
            if not keys:
                print("No sessions with unconsolidated messages.")
                return
            print(f"Consolidating {len(keys)} session(s)...")
            unfinished = asyncio.run(_run(keys))
        else:
            print(f"Consolidating session: {session_key}")
            unfinished = asyncio.run(_run([session_key]))
    finally:
        vector_memory.close()

    if unfinished:
        print(f"\n{unfinished} session(s) did not finish consolidating.", file=sys.stderr)
        sys.exit(1)
    from kiro_crew.config.paths import data_home_display

    print(f"\nDone. Check {data_home_display('skills', 'auto')}/ for new skills.")
