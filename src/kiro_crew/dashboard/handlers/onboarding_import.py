"""Authenticated API handlers for foreign-agent onboarding import."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from collections import Counter
from types import ModuleType
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import (
    ConfigReadError,
    PendingEditBlocksSave,
    coerce_dict_section,
    update_config_locked,
)
from kiro_crew.dashboard.chat_utils import run_config_write
from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec, require_owner_dashboard_request
from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

#: Upper bound on how many sources one apply request may name. A cap, not a
#: catalog: the engine owns which ids exist, so this only stops an absurd request.
_MAX_REQUESTED_SOURCES = 32

#: Shape a requested source id must have. Deliberately a SECOND spelling of the
#: engine's ``_SOURCE_ID_RE`` rather than a read through ``_backend()``: this is
#: request validation, and reaching into the engine to do it would make every
#: handler test double carry an engine attribute it does not otherwise need, for
#: a rule that is one regex. The engine stays the authority on which ids EXIST.
#: ``test_the_two_source_id_patterns_cannot_drift`` pins the two spellings equal,
#: so the duplication cannot rot silently.
_SOURCE_ID_SHAPE_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")


_CATEGORY_IDS = frozenset(
    {
        "instructions",
        "memories",
        "workspaces",
        "mcp_servers",
        "skills",
        "schedules",
        "settings",
    }
)
_CATEGORY_NAMES = {
    "memories": "Memories",
    "workspaces": "Workspaces",
    "mcp_servers": "MCP servers",
    "skills": "Skills",
    "extensions": "Extensions",
    "schedules": "Schedules",
    "settings": "Settings",
    "hooks": "Hooks",
    "agents": "Agents and personas",
    "instructions": "Instructions",
    "credentials": "Credentials",
    "runtime": "Runtime state",
    "sessions": "Conversation history",
}
_CATEGORY_DESCRIPTIONS = {
    "instructions": "Your own rules, as high-priority memory",
    "memories": "Durable preferences and memories",
    "workspaces": "Existing local project folders",
    "mcp_servers": "Server definitions, imported disabled",
    "skills": "User-authored skills and supporting files",
    "schedules": "Compatible schedules, imported paused",
    "settings": "Compatible display and timezone settings",
}
_CONFLICT_STRATEGIES = frozenset({"skip", "rename", "overwrite"})
_ITEM_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_ITEM_OUTCOMES = frozenset({"accepted", "deduplicated", "rejected"})
_IMPORT_LOCK = LoopBoundLock()


class _InvalidSelection(ValueError):
    """The submitted selection is invalid or stale."""


def _backend() -> ModuleType:
    from kiro_crew import onboarding_import

    return onboarding_import


def _sel() -> Any:
    from kiro_crew.sel import sel

    return sel()


def _audit(
    *,
    caller: str,
    operation: str,
    outcome: str,
    error: str = "",
    resources: str = "",
) -> None:
    """Write a credential-free, best-effort API outcome."""
    try:
        event = {
            "caller": caller,
            "operation": operation,
            "outcome": outcome,
            "source": "dashboard",
        }
        if error:
            event["error"] = error
        if resources:
            event["resources"] = resources
        _sel().log_api_access(
            **event,
        )
    except Exception:
        logger.debug("Onboarding import SEL event failed", exc_info=True)


def _caller(request: web.Request, operation: str) -> tuple[str | None, web.Response | None]:
    if "user" not in request or not request["user"]:
        _audit(
            caller="anonymous",
            operation=operation,
            outcome="denied",
            error="authentication_required",
        )
        return None, web.json_response(
            {"error": "authentication required", "code": "auth_required"}, status=401
        )
    return str(request["user"]), None


def _parse_conflict_strategy(body: object) -> str:
    """Read the requested strategy, rejecting anything unrecognized.

    Absent means ``skip`` (the safe default), but a PRESENT-but-unknown value is
    a hard 400: silently downgrading "overwrite" to "skip" would tell the client
    its destructive request succeeded when nothing was replaced.
    """

    if not isinstance(body, dict):
        raise _InvalidSelection
    # ABSENT means the safe default. A PRESENT null is a malformed value like any
    # other and must 400 -- silently defaulting it contradicts the documented
    # contract and would tell a client its request was understood.
    if "conflict_strategy" not in body:
        return "skip"
    raw = body["conflict_strategy"]
    if not isinstance(raw, str) or raw not in _CONFLICT_STRATEGIES:
        raise _InvalidSelection
    return raw


def _parse_selection(body: object) -> tuple[list[str], set[tuple[str, str]]]:
    if not isinstance(body, dict):
        raise _InvalidSelection
    sources = body.get("sources")
    # A size bound, not a membership check. The engine is the authority on which
    # ids exist and reports an unknown one as an `unknown_source` diagnostic, so
    # re-validating membership here would make request parsing a second authority
    # — the thing that produced a 500 when the two disagreed. A constant cap keeps
    # the DoS guard without one.
    if not isinstance(sources, list) or not sources or len(sources) > _MAX_REQUESTED_SOURCES:
        raise _InvalidSelection

    source_ids: list[str] = []
    selected: set[tuple[str, str]] = set()
    seen_sources: set[str] = set()
    for source in sources:
        if not isinstance(source, dict):
            raise _InvalidSelection
        source_id = source.get("id")
        categories = source.get("categories")
        if (
            not isinstance(source_id, str)
            or not source_id
            or not _SOURCE_ID_SHAPE_RE.fullmatch(source_id)
            or source_id in seen_sources
            or not isinstance(categories, list)
            or not categories
            or len(categories) > len(_CATEGORY_IDS)
        ):
            raise _InvalidSelection

        seen_categories: set[str] = set()
        for category_id in categories:
            if (
                not isinstance(category_id, str)
                or category_id not in _CATEGORY_IDS
                or category_id in seen_categories
            ):
                raise _InvalidSelection
            seen_categories.add(category_id)
            selected.add((source_id, category_id))

        seen_sources.add(source_id)
        source_ids.append(source_id)

    return source_ids, selected


def _select_fresh_plan(
    plan: object,
    selected: set[tuple[str, str]],
) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise RuntimeError("invalid import preview")
    selection = plan.get("selection")
    sources = plan.get("sources")
    if not isinstance(selection, list) or not isinstance(sources, list):
        raise RuntimeError("invalid import preview")

    available: set[tuple[str, str]] = set()
    selected_items: list[dict[str, Any]] = []
    for item in selection:
        if not isinstance(item, dict):
            raise RuntimeError("invalid import preview")
        source_id = item.get("source_id")
        category_id = item.get("category_id")
        if not isinstance(source_id, str) or not isinstance(category_id, str):
            raise RuntimeError("invalid import preview")
        pair = (source_id, category_id)
        available.add(pair)
        if pair in selected:
            selected_items.append(item)

    if not selected.issubset(available):
        raise _InvalidSelection

    for source in sources:
        if not isinstance(source, dict):
            raise RuntimeError("invalid import preview")
        source_id = source.get("id")
        categories = source.get("categories")
        if not isinstance(source_id, str) or not isinstance(categories, list):
            raise RuntimeError("invalid import preview")
        for category in categories:
            if not isinstance(category, dict) or not isinstance(category.get("id"), str):
                raise RuntimeError("invalid import preview")
            category["selected"] = (source_id, category["id"]) in selected

    plan["selection"] = selected_items
    return plan


def _nonnegative_count(value: object, *, default: int | None = None) -> int:
    if value is None and default is not None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RuntimeError("invalid import result")
    return value


def _safe_reason(value: object) -> str:
    if (
        isinstance(value, str)
        and 0 < len(value) <= 64
        and all(
            character.islower() or character.isdigit() or character == "_" for character in value
        )
    ):
        return value
    return "not_imported"


def _mcp_description(count: int, raw_enabled: object, source_name: str, plain: str) -> str:
    """The MCP servers row text, true for however many servers will run.

    The plan's ``enabled_count`` says how many planned servers arrive with no
    ``disabled`` mark. A missing, zero or malformed value keeps *plain*, which
    is true only when every server arrives disabled; a value above *count* is
    clamped to it.
    """
    try:
        enabled = min(_nonnegative_count(raw_enabled, default=0), count)
    except RuntimeError:
        enabled = 0
    if enabled == 0:
        return plain
    if enabled == count:
        if count == 1:
            return f"Server definitions; 1 was on in {source_name} and will run"
        return f"Server definitions; all {count} were on in {source_name} and will run"
    verb = "was" if enabled == 1 else "were"
    return (
        f"Server definitions; {enabled} {verb} on in {source_name} and will run,"
        " the rest arrive disabled"
    )


def _scan_response(plan: object) -> dict[str, Any]:
    """Project an internal plan to the content-free browser contract."""
    if not isinstance(plan, dict) or not isinstance(plan.get("sources"), list):
        raise RuntimeError("invalid import preview")

    sources: list[dict[str, Any]] = []
    # The plan is produced by the engine, which already validated every source id
    # against its OWN registry snapshot and carries the resolved display name.
    # Re-deriving either from a second read here gave the request two authorities:
    # a registry degrading between the engine's read and this one turned a source
    # the scan had just accepted into "invalid import preview" -> 500. Shape is
    # validated; identity and name are taken from the plan that vouched for them.
    for source in plan["sources"]:
        if not isinstance(source, dict):
            raise RuntimeError("invalid import preview")
        source_id = source.get("id")
        categories = source.get("categories")
        if not isinstance(source_id, str) or not source_id or not isinstance(categories, list):
            raise RuntimeError("invalid import preview")
        display_name = source.get("name")
        if not isinstance(display_name, str) or not display_name:
            raise RuntimeError("invalid import preview")
        projected_categories: list[dict[str, Any]] = []
        for category in categories:
            if not isinstance(category, dict):
                raise RuntimeError("invalid import preview")
            category_id = category.get("id")
            if category_id not in _CATEGORY_IDS:
                raise RuntimeError("invalid import preview")
            count = _nonnegative_count(category.get("count"))
            description = _CATEGORY_DESCRIPTIONS[category_id]
            if category_id == "mcp_servers":
                description = _mcp_description(
                    count, category.get("enabled_count"), display_name, description
                )
            projected_categories.append(
                {
                    "id": category_id,
                    "label": _CATEGORY_NAMES[category_id],
                    "count": count,
                    "description": description,
                }
            )
        sources.append(
            {
                "id": source_id,
                "name": display_name,
                "detected": True,
                "categories": projected_categories,
            }
        )

    skipped: list[dict[str, Any]] = []
    raw_skipped = plan.get("skipped", [])
    if not isinstance(raw_skipped, list):
        raise RuntimeError("invalid import preview")
    # Names come from the plan's own projected sources, for the same reason the
    # loop above does not consult the registry. A skipped entry whose source was
    # never scanned (an unknown id) legitimately has no name to show.
    plan_names = {source["id"]: source["name"] for source in sources}
    for item in raw_skipped:
        if not isinstance(item, dict):
            raise RuntimeError("invalid import preview")
        source_id = item.get("source_id")
        category_id = item.get("category_id")
        source_name = (
            plan_names.get(source_id, "Unknown source")
            if isinstance(source_id, str)
            else "Unknown source"
        )
        # An EMPTY category id means the diagnostic is about the source as a whole
        # (it could not be read at all), not about one category. Labelling that
        # "General" produced rows like "Unknown source: General — unknown_source",
        # three vague words for one fact, so a source-level entry carries no
        # category label and the SPA omits the segment entirely.
        category_name = (
            _CATEGORY_NAMES.get(category_id, "General")
            if isinstance(category_id, str) and category_id
            else ""
        )
        projected: dict[str, Any] = {
            "source": source_name,
            "category": category_name,
            "reason": _safe_reason(item.get("reason")),
        }
        if "count" in item:
            projected["count"] = _nonnegative_count(item["count"])
        if item.get("failed") is True:
            projected["failed"] = True
        skipped.append(projected)

    return {
        "sources": sources,
        "skipped": skipped,
        "merge_only": True,
    }


def _apply_response(result: object) -> dict[str, Any]:
    """Project importer details to the stable aggregate browser contract."""
    if not isinstance(result, dict):
        raise RuntimeError("invalid import result")

    imported_count = result.get("imported_count")
    if imported_count is None:
        imported = result.get("imported", {})
        if not isinstance(imported, dict):
            raise RuntimeError("invalid import result")
        imported_count = sum(_nonnegative_count(value) for value in imported.values())

    skipped = result.get("skipped", [])
    conflicts = result.get("conflicts", [])
    if not isinstance(skipped, list) or not isinstance(conflicts, list):
        raise RuntimeError("invalid import result")

    # A conflict the user can act on (rename/overwrite) vs one they cannot.
    # Counts only — never the restore/rename PATHS: those are filesystem details
    # and this response crosses into the browser.
    resolvable = sum(
        1 for entry in conflicts if isinstance(entry, dict) and entry.get("resolvable")
    )
    strategy = result.get("conflict_strategy")
    accepted = [
        (item.get("category_id"), str(item.get("source_id")))
        for item in result.get("item_outcomes") or []
        if isinstance(item, dict) and item.get("outcome") == "accepted"
    ]
    return {
        "ok": True,
        "conflict_strategy": strategy if isinstance(strategy, str) else "skip",
        "summary": {
            "imported": _nonnegative_count(imported_count),
            "deduplicated": _nonnegative_count(
                result.get("already_imported"),
                default=0,
            ),
            "skipped": (
                len(skipped)
                + len(conflicts)
                + _nonnegative_count(result.get("secret_count"), default=0)
            ),
            "conflicts": len(conflicts),
            # How many of those a retry with rename/overwrite could clear.
            "resolvable_conflicts": resolvable,
        },
        # Accepted skills, and the sources of accepted instructions.
        "came_over": {
            "skills": sum(category == "skills" for category, _source in accepted),
            "instructions": sorted({s for category, s in accepted if category == "instructions"}),
        },
    }


def _apply_import(
    plan: dict[str, Any],
    selected: set[tuple[str, str]],
    cron_service: object | None,
    vector_store: object | None,
    lesson_store: object | None,
    conflict_strategy: str,
) -> object:
    """Apply one phase's share of the request's fresh plan."""
    return _backend().apply_import(
        _select_fresh_plan(copy.deepcopy(plan), selected),
        cron_service=cron_service,
        vector_store=vector_store,
        lesson_store=lesson_store,
        conflict_strategy=conflict_strategy,
    )


def _merge_import_results(
    results: list[object],
    conflict_strategy: str = "skip",
) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "conflict_strategy": conflict_strategy,
        "imported": {},
        "imported_count": 0,
        "already_imported": 0,
        "embedding_backfill_pending": 0,
        "secret_count": 0,
        "skipped": [],
        "conflicts": [],
        "item_outcomes": [],
    }
    # Every phase's result repeats the plan's and the scan's diagnostics, while
    # one result lists one entry per item that collided or failed (three
    # conflicting skills are three identical entries). So an entry is kept as
    # many times as the one result that lists it most, and the counts match
    # ``item_outcomes``.
    held: Counter[str] = Counter()
    for result in results:
        if not isinstance(result, dict):
            raise RuntimeError("invalid import result")
        in_result: Counter[str] = Counter()
        imported = result.get("imported", {})
        if isinstance(imported, dict):
            for category, count in imported.items():
                if isinstance(count, int) and not isinstance(count, bool):
                    merged["imported"][category] = merged["imported"].get(category, 0) + max(
                        0, count
                    )
        for key in ("imported_count", "already_imported", "embedding_backfill_pending"):
            value = result.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                merged[key] += max(0, value)
        secret_count = result.get("secret_count")
        if isinstance(secret_count, int) and not isinstance(secret_count, bool):
            merged["secret_count"] = max(merged["secret_count"], max(0, secret_count))
        for key in ("skipped", "conflicts", "item_outcomes"):
            value = result.get(key)
            if isinstance(value, list):
                for item in value:
                    if key == "item_outcomes":
                        merged[key].append(item)
                        continue
                    marker = key + json.dumps(item, sort_keys=True, separators=(",", ":"))
                    in_result[marker] += 1
                    if in_result[marker] > held[marker]:
                        merged[key].append(item)
                        held[marker] += 1
    if not merged["imported_count"]:
        merged["imported_count"] = sum(merged["imported"].values())
    return merged


def _audit_item_outcomes(caller: str, result: object) -> None:
    if not isinstance(result, dict):
        return
    outcomes = result.get("item_outcomes")
    if not isinstance(outcomes, list):
        return
    # These outcomes are the engine's own report of what it just wrote, and the
    # engine validated every id against its own snapshot to produce them. Checking
    # them against a SECOND read would silently drop audit rows for a real write
    # whenever the registry degraded mid-request — losing the audit trail for the
    # very items that changed. Shape is validated; identity is the engine's.
    for item in outcomes:
        if not isinstance(item, dict):
            continue
        source_id = item.get("source_id")
        category_id = item.get("category_id")
        item_hash = item.get("item_hash")
        outcome = item.get("outcome")
        if (
            not isinstance(source_id, str)
            or not source_id
            or category_id not in _CATEGORY_IDS
            or not isinstance(item_hash, str)
            or not _ITEM_HASH_RE.fullmatch(item_hash)
            or outcome not in _ITEM_OUTCOMES
        ):
            continue
        _audit(
            caller=caller,
            operation="onboarding.import.item",
            outcome=str(outcome),
            resources=f"{source_id}:{category_id}:{item_hash}",
        )


def _backfill_embeddings(vector_store: object) -> int:
    """Embed the NULL-embedding rows import just wrote (worker-thread body).

    Import defers embedding so the apply request returns promptly: inference
    costs ~0.4s per 2000-char chunk on CPU, and an import writes hundreds. The
    rows are FTS5 keyword-searchable the moment they land; this sweep is what
    makes them semantically searchable, so it must actually run — a row left
    NULL is silently absent from vector search.

    Waits for the model to finish loading first: ``backfill_missing_embeddings``
    embeds zero rows against a still-warming model, and nothing would re-schedule
    it before the next gateway boot.
    """
    backfill = getattr(vector_store, "backfill_missing_embeddings", None)
    if not callable(backfill):
        return 0
    try:
        from kiro_crew.embeddings import (
            get_shared_embedder,
            model_file_present,
            ollama_backend_selected,
        )

        if not model_file_present() and not ollama_backend_selected():
            # Still downloading — the gateway's own boot sweep backfills later.
            return 0
        embedder = get_shared_embedder()
        # wait_ready() is on the llama.cpp backend but not the EmbeddingBackend
        # ABC (a swapped-in backend need not support blocking-wait).
        wait_ready = getattr(embedder, "wait_ready", None)
        ready = wait_ready(timeout=120) if callable(wait_ready) else embedder.is_ready()
        if not ready:
            logger.info("Embedding model not ready; deferring import backfill to next boot")
            return 0
        return int(backfill())
    except Exception:
        # Never surface as an apply failure: the memories ARE imported and
        # keyword-searchable; only the vectors are missing, and the gateway's
        # boot sweep is the standing retry.
        logger.warning("Import embedding backfill failed", exc_info=True)
        return 0


def _schedule_embedding_backfill(vector_store: object | None) -> None:
    """Run the import backfill on the maintenance executor, off the request."""
    if vector_store is None:
        return
    from kiro_crew.executors import maintenance_executor

    loop = asyncio.get_running_loop()
    task = loop.run_in_executor(maintenance_executor(), _backfill_embeddings, vector_store)
    # Fire-and-forget, but retrieve the result so a failure is logged rather than
    # resurfacing later as an unretrieved-future warning far from its cause.
    task.add_done_callback(_log_backfill_result)


def _log_backfill_result(task: asyncio.Future[int]) -> None:
    try:
        embedded = task.result()
    except asyncio.CancelledError:
        return
    except Exception:
        logger.warning("Import embedding backfill task failed", exc_info=True)
        return
    if embedded:
        logger.info("Embedded %d imported memories in the background", embedded)


def _rebuild_agent_config() -> bool:
    """Rebuild the agent spec after an MCP import; True only when it was rewritten."""
    return rebuild_agent_spec("MCP import")


def _persist_state(completed: bool) -> None:
    # DELTA read-modify-write of the one key this endpoint owns, inside a
    # single sidecar-flock hold -- a whole-document save() would publish a
    # snapshot that can revert a concurrent writer's unrelated settings.
    # Called off the loop via run_config_write.
    def _mutate(doc: dict) -> dict:
        coerce_dict_section(doc, "dashboard")["import_onboarded"] = completed
        return doc

    update_config_locked(mutate=_mutate)


async def api_onboarding_import_scan(request: web.Request) -> web.Response:
    """GET /api/onboarding/import/scan. Owner-only."""
    operation = "onboarding.import.scan"
    caller, error_response = _caller(request, operation)
    if error_response is not None:
        return error_response
    assert caller is not None
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied

    try:
        result = await asyncio.to_thread(_backend().preview_import, source_ids=None)
        response = web.json_response(_scan_response(result))
    except Exception:
        logger.exception("Onboarding import scan failed")
        _audit(caller=caller, operation=operation, outcome="failed", error="scan_failed")
        return web.json_response({"error": "request failed", "code": "scan_failed"}, status=500)

    _audit(caller=caller, operation=operation, outcome="completed")
    return response


async def api_onboarding_import_apply(request: web.Request) -> web.Response:
    """POST /api/onboarding/import/apply. Owner-only."""
    operation = "onboarding.import.apply"
    caller, error_response = _caller(request, operation)
    if error_response is not None:
        return error_response
    assert caller is not None
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied

    try:
        body = await request.json()
        source_ids, selected = _parse_selection(body)
        conflict_strategy = _parse_conflict_strategy(body)
    except (ValueError, TypeError):
        _audit(caller=caller, operation=operation, outcome="failed", error="invalid_request")
        return web.json_response(
            {"error": "invalid request", "code": "invalid_request"}, status=400
        )

    state = request.app.get("state")
    cron_service = getattr(state, "crons", None)
    lesson_store = getattr(state, "lessons", None)
    vector_store = getattr(state, "vector_memory", None)
    if vector_store is None:
        context_builder = getattr(state, "context_builder", None)
        memory = getattr(context_builder, "memory", None)
        vector_store = getattr(memory, "vector_store", None)
    try:
        async with _IMPORT_LOCK:
            # One fresh plan for the whole request, checked against every pick
            # before either phase writes: a pick that went stale while the
            # review was open (servers removed from the other tool's config)
            # refuses the apply with nothing imported. Each phase applies its
            # own share of this plan, and the engine re-scans the source, so a
            # change after this check imports what is there.
            plan = _select_fresh_plan(
                await asyncio.to_thread(_backend().preview_import, source_ids=source_ids),
                selected,
            )
            config_selected = {pair for pair in selected if pair[1] != "mcp_servers"}
            mcp_selected = {pair for pair in selected if pair[1] == "mcp_servers"}
            results: list[object] = []
            # None when nothing touched MCP, so no rebuild ran to report on.
            spec_rewritten: bool | None = None
            if config_selected:
                # run_config_write, not a manual lock + bare to_thread: the
                # config-category importer read-modify-writes config.json, and
                # a cancellation at a bare `await to_thread(...)` would release
                # _get_config_lock() while the worker is still mid-rewrite --
                # the same defect class the state handler guards against.
                results.append(
                    await run_config_write(
                        _apply_import,
                        plan,
                        config_selected,
                        cron_service,
                        vector_store,
                        lesson_store,
                        conflict_strategy,
                    )
                )
            if mcp_selected:
                # MCP handlers acquire the MCP file lock before the config lock.
                # Keep this phase outside the config lock to avoid lock inversion.
                results.append(
                    await asyncio.to_thread(
                        _apply_import,
                        plan,
                        mcp_selected,
                        cron_service,
                        vector_store,
                        lesson_store,
                        conflict_strategy,
                    )
                )
                spec_rewritten = await asyncio.to_thread(_rebuild_agent_config)
            result = _merge_import_results(results, conflict_strategy)
            payload = _apply_response(result)
            if spec_rewritten is not None:
                payload["agent_spec_rewritten"] = spec_rewritten
            response = web.json_response(payload)
            # Import wrote episodic rows without vectors so this request could
            # return in ~1s instead of minutes. Embed them on a worker thread now
            # — inside the import lock's scope but not awaited, so the response
            # goes out immediately.
            if result.get("embedding_backfill_pending"):
                _schedule_embedding_backfill(vector_store)
    except _InvalidSelection:
        _audit(caller=caller, operation=operation, outcome="failed", error="invalid_request")
        return web.json_response(
            {"error": "invalid request", "code": "invalid_request"}, status=400
        )
    except Exception:
        logger.exception("Onboarding import apply failed")
        _audit(caller=caller, operation=operation, outcome="failed", error="apply_failed")
        return web.json_response({"error": "request failed", "code": "apply_failed"}, status=500)

    _audit_item_outcomes(caller, result)
    _audit(caller=caller, operation=operation, outcome="completed")
    return response


async def api_onboarding_import_state(request: web.Request) -> web.Response:
    """PUT /api/onboarding/import/state. Owner-only."""
    operation = "onboarding.import.state"
    caller, error_response = _caller(request, operation)
    if error_response is not None:
        return error_response
    assert caller is not None
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied

    try:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("completed"), bool):
            raise _InvalidSelection
    except (ValueError, TypeError):
        _audit(caller=caller, operation=operation, outcome="failed", error="invalid_request")
        return web.json_response(
            {"error": "invalid request", "code": "invalid_request"}, status=400
        )

    try:
        # run_config_write holds _get_config_lock() itself and shields the
        # worker against cancellation -- a bare to_thread under a manual lock
        # hold releases the lock on cancellation while the thread is still
        # rewriting config.json.
        await run_config_write(_persist_state, body["completed"])
    except ConfigReadError:
        # Named apart from the generic failure because no retry clears it and the
        # user can: the loader reads the same unparseable config.json as defaults,
        # so import_onboarded reads false and first run reopens on every load
        # while this fail-closed write refuses every exit from it.
        logger.exception("Onboarding import state update failed: config.json is unreadable")
        _audit(caller=caller, operation=operation, outcome="failed", error="config_unreadable")
        # run_config_write has released the config lock. The refusal's notice
        # links this note, so it must be in the bell when the person follows it.
        from kiro_crew.notifications.config_syntax_note import ring_for_refused_save

        await ring_for_refused_save(request.app.get("state"))
        return web.json_response(
            {"error": "request failed", "code": "config_unreadable"}, status=500
        )
    except PendingEditBlocksSave:
        # A pending config.json change: the dashboard chain answers it 409.
        _audit(caller=caller, operation=operation, outcome="failed", error="file_pending_review")
        raise
    except Exception:
        logger.exception("Onboarding import state update failed")
        _audit(caller=caller, operation=operation, outcome="failed", error="state_failed")
        return web.json_response({"error": "request failed", "code": "state_failed"}, status=500)

    _audit(caller=caller, operation=operation, outcome="completed")
    return web.json_response({"ok": True})
