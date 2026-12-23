"""Route registration for memory, speech-to-text, and semantic vector memory.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import handlers, stt_stream


def register(app: web.Application) -> None:
    """Register the memory routes on *app*."""
    # Memory
    app.router.add_get("/api/memory/preferences", handlers.api_memory_preferences)
    app.router.add_put("/api/memory/preferences", handlers.api_memory_preferences)
    app.router.add_get("/api/memory/projects", handlers.api_memory_projects)
    app.router.add_put("/api/memory/projects", handlers.api_memory_projects)
    app.router.add_get("/api/memory/history", handlers.api_memory_history)
    app.router.add_put("/api/memory/history", handlers.api_memory_history)
    app.router.add_get("/api/memory/settings", handlers.api_memory_settings)
    app.router.add_put("/api/memory/settings", handlers.api_memory_settings)

    # STT (Speech-to-Text)
    app.router.add_get("/api/config/stt", handlers.api_stt_config)
    app.router.add_put("/api/config/stt", handlers.api_stt_config)
    app.router.add_get("/api/stt/status", handlers.api_stt_status)
    app.router.add_get("/api/stt/vocabularies", handlers.api_stt_vocabularies)
    app.router.add_post("/api/stt/prepare", handlers.api_stt_prepare)
    app.router.add_post("/api/stt/prewarm", handlers.api_stt_prewarm)
    app.router.add_post("/api/stt/polish", handlers.api_stt_polish)
    app.router.add_post("/api/stt/ffmpeg/download", handlers.api_stt_ffmpeg_download)
    app.router.add_post("/api/stt/transcribe", handlers.api_stt_transcribe)
    app.router.add_get("/api/ws/stt", stt_stream.api_ws_stt)

    # Vector Memory (Semantic)
    app.router.add_get("/api/memory/records", handlers.api_memory_records)
    app.router.add_post("/api/memory/records", handlers.api_memory_records)
    app.router.add_post("/api/memory/records/refresh", handlers.api_memory_records_refresh)
    app.router.add_get("/api/memory/records/history", handlers.api_memory_record_history)
    app.router.add_post("/api/memory/bulk/preview", handlers.api_memory_bulk_preview)
    app.router.add_post("/api/memory/bulk/apply", handlers.api_memory_bulk_apply)
    app.router.add_get("/api/memory/semantic", handlers.api_memory_semantic)
    app.router.add_put("/api/memory/semantic", handlers.api_memory_semantic_write)
    app.router.add_delete("/api/memory/semantic/{key:.+}", handlers.api_memory_semantic_delete)
    app.router.add_get("/api/memory/events", handlers.api_memory_events)
    app.router.add_get("/api/memory/carve", handlers.api_memory_carve)
    app.router.add_get("/api/memory/embedding-status", handlers.api_memory_embedding_status)
    app.router.add_post("/api/memory/enable-embeddings", handlers.api_memory_enable_embeddings)
    app.router.add_post("/api/memory/embedding-model", handlers.api_memory_embedding_model)
    app.router.add_post("/api/memory/disable-embeddings", handlers.api_memory_disable_embeddings)
    app.router.add_get("/api/memory/episodic/search", handlers.api_memory_episodic_search)
    app.router.add_get("/api/memory/episodic", handlers.api_memory_episodic_list)
    app.router.add_delete("/api/memory/episodic/{id}", handlers.api_memory_episodic_delete)
    app.router.add_get("/api/memory/stats", handlers.api_memory_stats)
    app.router.add_post("/api/memory/migrate", handlers.api_memory_migrate)
    app.router.add_post("/api/memory/import", handlers.api_memory_import)
    app.router.add_get("/api/memory/context-preview", handlers.api_memory_context_preview)
    app.router.add_post("/api/memory/consolidate", handlers.api_memory_consolidate)
    app.router.add_get("/api/session/archive", handlers.api_session_archive_list)
    app.router.add_get("/api/session/archive/{name}", handlers.api_session_archive_read)
    app.router.add_get("/api/memory/observability", handlers.api_memory_observability)
    app.router.add_get("/api/memory/graph", handlers.api_memory_graph)
    app.router.add_get("/api/memory/graph/overview", handlers.api_memory_graph_overview)
    app.router.add_get("/api/memory/graph/nodes", handlers.api_memory_graph_nodes)
    app.router.add_get("/api/memory/graph/search", handlers.api_memory_graph_search)
    app.router.add_post("/api/memory/graph/select", handlers.api_memory_graph_select)
    app.router.add_post("/api/memory/promote", handlers.api_memory_promote)

    # Memory store administration (owner-gated; handlers/memory_admin.py).
    # ``/api/memory/retired/restore`` is registered BEFORE its parent literal so
    # the two-segment path can never be reached through a pattern that grows on
    # ``/api/memory/retired`` later.
    app.router.add_post("/api/memory/retired/restore", handlers.api_memory_retired_restore)
    app.router.add_get("/api/memory/retired", handlers.api_memory_retired)
    app.router.add_get("/api/memory/stores", handlers.api_memory_stores)
    app.router.add_get("/api/memory/ownerless-stores", handlers.api_memory_ownerless_stores)
    app.router.add_get("/api/memory/backups", handlers.api_memory_backups)
    app.router.add_post("/api/memory/backup", handlers.api_memory_backup)
    app.router.add_post("/api/memory/restore", handlers.api_memory_restore)
    app.router.add_post("/api/memory/restore/cancel", handlers.api_memory_restore_cancel)
    # The new-Crew wizard’s account source list (handlers/launch_sources.py):
    # the machine owner's own browser session only.
    app.router.add_get(
        "/api/memory/cloud-restore/instances", handlers.api_memory_cloud_restore_instances
    )
    # Deletes this Crew's own memory from the Kiro account, one bounded step a
    # request (handlers/memory_cloud_erase.py): the machine owner's session only.
    app.router.add_post("/api/memory/cloud-sync/erase", handlers.api_memory_cloud_sync_erase)
    # What a sync pass held back, and the owner's answer that deletes the held
    # removals on this machine (handlers/memory_cloud_held.py): the same session only.
    app.router.add_get("/api/memory/cloud-sync/held", handlers.api_memory_cloud_sync_held)
    app.router.add_post(
        "/api/memory/cloud-sync/held/apply", handlers.api_memory_cloud_sync_held_apply
    )
    app.router.add_get("/api/memory/recall", handlers.api_memory_recall)
    app.router.add_post("/api/memory/seed", handlers.api_memory_seed)
    app.router.add_get("/api/memory/copy-jobs", handlers.api_memory_copy_jobs)
    app.router.add_get("/api/memory/copy-jobs/outgoing", handlers.api_memory_copy_jobs_outgoing)
    app.router.add_post("/api/memory/copy-jobs/start", handlers.api_memory_copy_job_start)
    app.router.add_post("/api/memory/copy-jobs/undo", handlers.api_memory_copy_job_undo)
    # The one advancer of copy jobs: a copy goes on with no page open.
    from kiro_crew.dashboard import memory_copy_scheduler

    app.on_startup.append(memory_copy_scheduler.start_scheduler)
    app.on_cleanup.append(memory_copy_scheduler.stop_scheduler)

    # Kiro Memory, read through the engine (handlers/memory_kiro.py).
    app.router.add_get("/api/memory/kiro", handlers.api_memory_kiro_list)
    app.router.add_get("/api/memory/kiro/sync", handlers.api_memory_kiro_sync)
    app.router.add_get("/api/memory/kiro/items/{id}", handlers.api_memory_kiro_item)

    # Memory providers (handlers/memory_provider.py and memory_provider_migrations.py).
    # Literal sub-paths first; the revisions route before the greedy item id.
    app.router.add_get("/api/memory/provider/items", handlers.api_memory_provider_items)
    app.router.add_post("/api/memory/provider/items", handlers.api_memory_provider_items_create)
    app.router.add_get(
        "/api/memory/provider/items/{id:.+}/revisions",
        handlers.api_memory_provider_item_revisions,
    )
    app.router.add_get("/api/memory/provider/items/{id:.+}", handlers.api_memory_provider_item)
    app.router.add_patch("/api/memory/provider/items/{id:.+}", handlers.api_memory_provider_item)
    app.router.add_delete("/api/memory/provider/items/{id:.+}", handlers.api_memory_provider_item)
    app.router.add_get("/api/memory/provider/migrations", handlers.api_memory_provider_migrations)
    app.router.add_post("/api/memory/provider/migrations", handlers.api_memory_provider_migrations)
    app.router.add_post(
        "/api/memory/provider/migrations/{id}/resume",
        handlers.api_memory_provider_migration_resume,
    )
    app.router.add_post(
        "/api/memory/provider/migrations/{id}/rollback",
        handlers.api_memory_provider_migration_rollback,
    )
    app.router.add_get(
        "/api/memory/provider/migrations/{id}", handlers.api_memory_provider_migration
    )
    app.router.add_delete(
        "/api/memory/provider/migrations/{id}", handlers.api_memory_provider_migration
    )
    # Provider benchmarks (handlers/memory_provider_bench.py): owner runs, apps plan.
    app.router.add_get("/api/memory/provider/bench/suites", handlers.api_bench_suites)
    app.router.add_post(
        "/api/memory/provider/bench/suites/{id}/fetch", handlers.api_bench_suite_fetch
    )
    app.router.add_get("/api/memory/provider/bench/runs", handlers.api_bench_runs)
    app.router.add_post("/api/memory/provider/bench/runs", handlers.api_bench_runs)
    app.router.add_post(
        "/api/memory/provider/bench/runs/{id}/resume", handlers.api_bench_run_resume
    )
    app.router.add_get("/api/memory/provider/bench/runs/{id}/report", handlers.api_bench_run_report)
    app.router.add_get("/api/memory/provider/bench/runs/{id}", handlers.api_bench_run)
    app.router.add_delete("/api/memory/provider/bench/runs/{id}", handlers.api_bench_run)
    app.router.add_get("/api/memory/provider/bench/compare", handlers.api_bench_compare)
    app.router.add_get("/api/memory/provider/bench/evalsets", handlers.api_bench_evalsets)
    app.router.add_post("/api/memory/provider/bench/evalsets", handlers.api_bench_evalsets)
    app.router.add_get("/api/memory/provider/bench/evalsets/{id}", handlers.api_bench_evalset)
    app.router.add_delete("/api/memory/provider/bench/evalsets/{id}", handlers.api_bench_evalset)
    app.router.add_get("/api/memory/provider/export", handlers.api_memory_provider_export)
    app.router.add_post("/api/memory/provider/import", handlers.api_memory_provider_import)
    app.router.add_post(
        "/api/memory/provider/conformance", handlers.api_memory_provider_conformance
    )
    app.router.add_get("/api/memory/provider", handlers.api_memory_provider_get)
    app.router.add_put("/api/memory/provider", handlers.api_memory_provider_put)

    # Crons, lessons, spawn, taskrunner, send-message, notifications
    # are registered via _register_mcp_routes() above.
