"""Every reader and writer of Crew's memory asks the provider resolver first.

A missed writer would keep writing Crew's own stores while a provider answers reads,
which leaves two truths after a switch back. This test names each chokepoint and
secondary writer, by module and function, and fails when that function does not
reach the resolver. A new writer of Crew's memory joins the table.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"

#: (module path under src/kiro_crew, function name, the resolver entry it calls)
WRITERS = [
    ("context_assembly/session_start.py", "build_session_context", "session_route"),
    ("context_assembly/store_admission.py", "turn_lessons_block", "session_route"),
    ("context_assembly/store_admission.py", "compaction_lessons_block", "session_route"),
    ("context_assembly/store_admission.py", "embed_startup_query", "session_route"),
    ("context_assembly/store_admission.py", "prefetch_session_memory", "session_route"),
    ("dashboard/handlers/memory_member.py", "api_memory_recall", "session_route"),
    # A copy's owner checks, the provider refusal among them, live in copy_stores.
    ("dashboard/handlers/memory_member.py", "copy_stores", "provider_active_refusal"),
    ("dashboard/handlers/memory_member.py", "api_memory_seed", "copy_stores"),
    # A new press is refused while a provider replaces the target (a replayed one
    # is answered first). Undo asks the live check every view's actions come
    # from, and the scheduler asks it before every group.
    (
        "dashboard/handlers/memory_copy_jobs.py",
        "api_memory_copy_job_start",
        "provider_active_refusal",
    ),
    ("dashboard/handlers/memory_copy_jobs.py", "api_memory_copy_job_undo", "_check"),
    ("dashboard/handlers/memory_copy_jobs.py", "_check", "live_check"),
    ("dashboard/memory_copy_scheduler.py", "live_check", "copy_allowed"),
    ("dashboard/memory_copy_scheduler.py", "copy_allowed", "builtin_writes_allowed"),
    ("dashboard/handlers/cron_lessons.py", "api_lessons_create", "session_route"),
    ("dashboard/handlers/cron_lessons.py", "api_lessons_delete", "session_route"),
    ("dashboard/handlers/cron_lessons.py", "api_lessons_update", "session_route"),
    ("dashboard/handlers/cron_lessons.py", "api_lessons_trigger", "session_route"),
    ("dashboard/handlers/cron_lessons.py", "api_lessons", "session_route"),
    ("dashboard/handlers/memory.py", "_memory_write_gate", "provider_active_refusal"),
    ("dashboard/handlers/memory_admin.py", "api_memory_retired_restore", "provider_active_refusal"),
    ("history_consolidation_pass.py", "_consolidate", "session_route"),
    ("dashboard/handlers/change_cards.py", "_write", "builtin_writes_allowed"),
    ("taskrunner_parts/run_reporting.py", None, "session_route"),
    ("onboarding_import.py", "apply_import", "route_for"),
    ("cli_commands_learn.py", "_learn", "provider_replaces"),
    ("cli_commands_memory.py", "_memory_verb", "provider_replaces"),
    ("heartbeat.py", None, "builtin_background_allowed"),
    (
        "slack/gateway_runtime/memory_lifecycle.py",
        "_repair_store_once",
        "builtin_background_allowed",
    ),
    ("memory_dream.py", "gateway_visit", "builtin_background_allowed"),
    # Memory cloud sync writes what other machines saved into Crew's own stores.
    ("memory_cloud_sync/service.py", "targets", "builtin_background_allowed"),
    # The dashboard's one-time load writes another instance's memory into the stores;
    # every declared store is asked, and one a provider replaces refuses the load.
    ("memory_cloud_sync/restore_live.py", "_stores", "builtin_background_allowed"),
    (
        "slack/gateway_runtime/memory_lifecycle.py",
        "_auto_migrate_memory",
        "builtin_background_allowed",
    ),
]


def _function_sources(path: Path) -> dict[str, list[str]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    found: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.setdefault(node.name, []).append(ast.get_source_segment(source, node) or "")
    found[""] = [source]
    return found


@pytest.mark.parametrize(
    "module, function, entry", WRITERS, ids=[f"{m}:{f or '*'}" for m, f, _ in WRITERS]
)
def test_the_writer_reaches_the_resolver(module: str, function: str | None, entry: str) -> None:
    sources = _function_sources(SRC / module)
    bodies = sources.get(function or "", [])
    assert bodies, f"{module} has no function {function}: update this table"
    assert any(entry in body for body in bodies), (
        f"{module}:{function} no longer calls {entry}; a memory writer that skips the "
        "resolver keeps writing Crew's own stores while a provider replaces them"
    )
