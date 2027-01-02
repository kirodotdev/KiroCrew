"""Gateway HTTP handlers for dynamic workflows.

These back both the chat ``workflow_*`` MCP tools (which call them with
``X-Internal-Secret``) and the Workflows dashboard tab. All reach the single
shared ``state.workflow_service`` (a ``WorkflowService`` owning the run registry +
runner). LLM-derived strings are redacted before they hit a response surface.

Routes (registered in dashboard/server.py):
  POST /api/workflows/author   {intent}           → {ok, source, meta} | {ok:false, errors}
  POST /api/workflows/run      {source, args?, name?, budget_total?, timeout_secs?}
                                                    → {run_id} | {error}
  GET  /api/workflows/runs                          → [{run_id, name, status, ...}]
  GET  /api/workflows/runs/{id}                     → {…, events:[…], plan?}  (full)
                                                      ``?plan=1`` adds ``plan``
  GET  /api/workflows/runs/{id}/agents/{agent_id}/transcript
                                                    → {entries:[…], dropped}  (one step's)
  POST /api/workflows/runs/{id}/cancel              → {cancelled: bool}
  POST /api/workflows/runs/{id}/promote             → save the original completed source
  GET/POST /api/workflows/runs/{id}/update-definition
                                                    → preview or append it as a revision
  GET  /api/workflows/definitions                   → reusable global definitions
  POST /api/workflows/definitions                   → explicitly save a definition
  GET/PATCH /api/workflows/definitions/{ref}        → view or append a revision
  DELETE /api/workflows/definitions/{ref}           → remove (tombstone) a saved workflow
  PUT  /api/workflows/definitions/{ref}/apps        → allow Crew API apps to run it, or stop
  POST /api/workflows/definitions/{ref}/run         → run the exact saved revision
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import math
from typing import Any, Awaitable, Callable, Optional

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import internal_memory_scope, read_bounded_json
from kiro_crew.dashboard.handlers.workflow_start_ask import model_start_refusal, read_arrival
from kiro_crew.dashboard.request_priority import owner_start_priority
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.workflow_step_mode import launch_on_arrival
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.workflows.library import APPS_ALLOWED_KEY
from kiro_crew.workflows.preview import plan_from_source
from kiro_crew.workflows.step_transcripts import get as step_transcript

logger = logging.getLogger(__name__)

_OP_DEFINITION_CREATE = "workflow_definition_create"
_OP_DEFINITION_UPDATE = "workflow_definition_update"
_OP_DEFINITION_REMOVE = "workflow_definition_remove"
_OP_DEFINITION_APPS = "workflow_definition_apps"
_OP_DEFINITION_RUN = "workflow_definition_run"
_OP_DEFINITION_PROMOTE = "workflow_definition_promote"
_OP_DEFINITION_UPDATE_PREVIEW = "workflow_definition_update_preview"


def _redact_obj(obj):
    """Recursively redact LLM-derived strings in a JSON-able structure.

    Redacts dict KEYS as well as values: agent output is parsed straight into
    these structures, so a credential can arrive as a mapping key (``{"ghp_…":
    …}``) and a values-only walk would pass it through untouched. Two distinct
    credential-shaped keys can collapse into one redacted key — losing a
    pathological key is strictly preferable to leaking the secret.

    A non-finite float (``inf``, ``-inf``, ``nan``) becomes ``None``: Python's
    ``json`` writes it as a bare ``Infinity``/``NaN`` token, which no browser
    ``JSON.parse`` accepts. A script reaches one through ``ctx.budget.remaining()``
    on a run without a budget.

    A tuple is walked like a list and comes back as one. The live
    ``workflow_run_event`` broadcast passes a run's raw result through here, so
    a script that returns a tuple holding ``inf`` would otherwise reach
    ``json.dumps`` untouched.
    """
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, str):
        s, _ = redact_exfiltration_urls(obj)
        s, _ = redact_credentials(s)
        return s
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {_redact_obj(k): _redact_obj(v) for k, v in obj.items()}
    return obj


async def _json_response_off_loop(payload: Any, *, status: int = 200) -> web.Response:
    """Redact + serialize ``payload`` on a worker thread, not the event loop.

    ``_redact_obj`` runs two regex redactors over every string in the payload
    and ``json.dumps`` walks it again. For the run and definition views the
    payload scales with stored data (a run detail snapshot with its event
    stream can be MBs; every saved definition carries its script source), so
    doing that work inline stalls every other request on the single-threaded
    loop.

    The loop-side ``json.dumps`` below is the detachment boundary: it runs
    synchronously on the event loop (no await, so no loop-driven mutation can
    interleave) and produces an immutable string. The worker thread then
    rebuilds its own structure from that string, so it only ever touches
    objects it created — it can never observe, or race, live registry state.
    """
    unredacted = json.dumps(payload)

    def _redact_and_serialize() -> str:
        return json.dumps(_redact_obj(json.loads(unredacted)))

    text = await asyncio.to_thread(_redact_and_serialize)
    return web.Response(text=text, status=status, content_type="application/json")


def _workflow_worker_keys(run_id: str) -> tuple[str, ...]:
    """The keys a run's worker sessions sit under (``wf:<run>:<n>`` and its kin).

    Bound to the run's admitted budget at attach, so a worker's ``spawn_run`` is
    charged to the person who started the workflow (``AdmissionService._binding``).
    """
    return tuple(f"{prefix}:{run_id}" for prefix in ("wf", "wf-pool", "wf-unpooled", "wf-worker"))


def _svc(request: web.Request):
    state: DashboardState = request.app["state"]
    return getattr(state, "workflow_service", None)


async def _resolve_fallback_folder_id(
    request: web.Request, ref: str
) -> tuple[str, Optional[web.Response]]:
    """Resolve a fallback-slot folder reference to an EXISTING folder id.

    ``ref`` is the opt-in folder for the ``workflow-<run_id>`` fallback session:
    a sidebar folder id or a ``/``-separated human path, like
    ``session_create``'s ``folder``. It must name a folder that ALREADY exists —
    nothing is created here. The run owns no identity under which to create a
    folder in the person's sidebar, so a reference that does not resolve is a
    caller-visible error, not a silent create or a silent drop.

    Resolution goes through the ONE canonical read-only resolver
    ``_resolve_chat_folder_id`` — imported here through the MCP facade
    ``kiro_crew.mcp_dashboard`` (which re-exports it), NOT from the owner module
    directly, so the facade-family boundary stays intact
    (``test_no_module_outside_the_family_imports_an_owner``). It accepts an id or
    a human path, refuses an ambiguous path (two folders rendering the same
    path, or a name that is both a folder and a nested path) with a message
    naming the candidates, and never builds a client or writes. The import is
    lazy (inside the function) to avoid an import cycle at module load. An empty
    ref (or ``root``) means "do not file" — ``("", None)`` — today's default.

    Returns ``(folder_id, None)`` on success, or ``("", response)`` with a ready
    400 the caller returns as-is when the folder is missing or ambiguous.
    """
    from kiro_crew.mcp_dashboard import _resolve_chat_folder_id

    ref = (ref or "").strip()
    if not ref or ref.lower() == "root":
        # No folder given (the common case): do not file, and do NOT touch
        # request state — a caller/test that passes no folder need not carry it.
        return "", None
    # A crew-member caller may not aim the fallback slot at the PERSON's sidebar
    # tree. ``_resolve_chat_folder_id`` below walks the whole unfiltered tree,
    # while ``api_chat_folders`` scopes a member's view to the folders it owns
    # plus its own home chain; resolving the raw ref here would let a member
    # probe the person's layout (existence vs 400, an ambiguous path's error
    # names ids) and file into a folder its read scope hides. There is no
    # reusable member-scoped filter to resolve against (``api_chat_folders``
    # builds its view inline), so the smallest fail-safe is to refuse any
    # non-empty folder for a member caller BEFORE resolving it, with one uniform
    # 400 whose text does not depend on whether the folder exists — nothing is
    # learned and nothing reaches the person's tree. ``workflow_expected_store``
    # is the verified member store ``_private_memory_refusal`` already read (set
    # non-empty only for an internal-auth member caller, ``None`` for the owner),
    # so the person's own calls are unchanged.
    if request.get("workflow_expected_store"):
        return "", web.json_response(
            {"error": "folder is not available for this caller", "code": "folder_unresolvable"},
            status=400,
        )
    state: DashboardState = request.app["state"]
    folder_id, err = _resolve_chat_folder_id(ref, state._folders)
    if err:
        return "", web.json_response({"error": err, "code": "folder_unresolvable"}, status=400)
    if not folder_id:
        return "", web.json_response(
            {"error": f"folder not found: {ref}", "code": "folder_unresolvable"},
            status=400,
        )
    # A mate's home folder (and everything inside it) holds only that mate's own
    # sessions. A fallback ``workflow-<run_id>`` slot may run on any store, so it
    # must never be filed there — the same refusal ``slot_create`` makes at a
    # chat's birth (``home_owner_of`` → ``mate_home_locked`` 403). The run's own
    # store is not resolved until admission (it is captured inside the service),
    # so this refuses on the one principal the handler already has: a mate's home
    # is refused for every caller, which is the fail-safe direction. It may turn
    # away the rare legitimate case of a run bound to that mate's store, but it
    # can never file into a home it should not; delivery re-checks against the
    # run's real store. The 403 body matches ``slot_create._mate_home_locked_response``
    # exactly; it is built here through this module's ``_error`` rather than
    # imported, because that helper is a private chat_api owner name the facade
    # boundary keeps behind ``chat_handlers``.
    from kiro_crew.dashboard.mate_folders import home_owner_of

    if home_owner_of(state._folders, folder_id):
        return "", _error(
            "this folder belongs to a Bot and is managed for you", "mate_home_locked", 403
        )
    return folder_id, None


def _sel():
    """Late-bind the shared SEL provider for handler-package import safety."""
    # Circular import: handlers.__init__ re-exports this module, while tests patch
    # the package-level sel seam that must be resolved at call time.
    import kiro_crew.dashboard.handlers as handlers  # noqa: F811

    return handlers.sel()


def _audit_authorization(
    request: web.Request,
    operation: str,
    outcome: str,
    *,
    error: str = "",
    resources: str = "",
) -> None:
    """Best-effort audit for a workflow authorization decision."""
    try:
        _sel().log_api_access(
            caller=str(request.get("app") or request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="browser_api",
            resources=resources or request.path,
            error=error,
        )
    except Exception:
        logger.warning("SEL logging failed for %s", operation, exc_info=True)


def _require_dashboard_user(request: web.Request, operation: str) -> Optional[web.Response]:
    """Allow only a positively authenticated dashboard-user request."""
    if request.get("app") == "":
        _audit_authorization(request, operation, "allowed")
        return None
    error = "workflow library mutations require the dashboard user"
    _audit_authorization(request, operation, "denied", error=error)
    return _error("dashboard user required", "dashboard_user_required", 403)


def _reject_app_caller(request: web.Request, operation: str) -> Optional[web.Response]:
    """Reject an app token before trusting its caller-supplied session header."""
    if not request.get("app"):
        _audit_authorization(request, operation, "allowed")
        return None
    error = "app tokens cannot start session-bound saved workflows"
    _audit_authorization(request, operation, "denied", error=error)
    return _error("dashboard user required", "dashboard_user_required", 403)


def _error(message: str, code: str, status: int) -> web.Response:
    if status == 400:
        return web.json_response({"error": message, "code": code}, status=400)
    if status == 403:
        return web.json_response({"error": message, "code": code}, status=403)
    if status == 404:
        return web.json_response({"error": message, "code": code}, status=404)
    if status == 409:
        return web.json_response({"error": message, "code": code}, status=409)
    if status == 500:
        return web.json_response({"error": message, "code": code}, status=500)
    if status == 503:
        return web.json_response({"error": message, "code": code}, status=503)
    raise ValueError(f"unsupported workflow error status: {status}")


#: Why an app-owned caller is refused on the workflow routes. ``derive_caller_app``
#: gives an app's own cron jobs and subagents their app's identity, so a cron an app
#: registered is refused here like the app's token.
_APP_CALLER_REFUSED = (
    "dashboard user required: an app, and any cron job or subagent an app owns, "
    "cannot use the workflow routes"
)


async def _private_memory_refusal(request: web.Request, operation: str) -> web.Response | None:
    """Authenticate the caller before a workflow can lose its private binding."""
    _store, refusal = await internal_memory_scope(
        request, operation, claimed_session=request.headers.get("X-Session-Key", "")
    )
    if refusal is not None:
        return refusal
    if request.get("app"):
        return _error(_APP_CALLER_REFUSED, "dashboard_user_required", 403)
    request["workflow_expected_store"] = (
        (_store or "") if request.get("internal_auth") is True else None
    )
    return None


async def _run_scope_refusal(
    request: web.Request, run_id: str, *, cancelling: bool = False
) -> web.Response | None:
    from kiro_crew.workflow_memory import WorkflowMemoryError, authorize_run

    refusal = await _private_memory_refusal(request, "workflow.access")
    if refusal is not None:
        return refusal
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    # ``authorize_run`` below takes a dashboard session as the owner, and a run
    # snapshot carries its script source, so the session must be the owner's or a
    # teammate's first. Internal callers stay under their run binding.
    owner_denied = await require_owner_for_dashboard_caller(request, "workflow.access")
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    registry = getattr(svc, "registry", None)
    handle = registry.get(run_id) if registry is not None else None
    try:
        await authorize_run(
            run_id,
            request.headers.get("X-Session-Key", ""),
            owner=request.get("app") == "" and request.get("internal_auth") is not True,
            required=bool(handle is not None and handle.execution_binding_version),
            record=handle.to_store_json() if handle is not None else None,
            require_active=not cancelling,
        )
    except (WorkflowMemoryError, ValueError):
        return _error("Workflow memory access refused", "workflow_memory_unavailable", 403)
    return None


def _lineage(value: Any) -> Optional[dict[str, Any]]:
    if not isinstance(value, dict):
        return None
    workflow_id = value.get("workflow_id")
    revision = value.get("revision")
    if not isinstance(workflow_id, str) or not workflow_id or not isinstance(revision, int):
        return None
    return {"workflow_id": workflow_id, "revision": revision}


async def api_workflow_definitions(request: web.Request) -> web.Response:
    """GET /api/workflows/definitions — list or locally search saved workflows."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    # Each definition carries its full script source.
    owner_denied = await require_owner_for_dashboard_caller(request, "workflow_definition_list")
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    search = (request.query.get("q") or "").strip()
    try:
        definitions = await asyncio.to_thread(svc.list_definitions, search)
    except Exception:
        logger.exception("workflow definition list failed")
        return _error("could not read saved workflows", "workflow_definition_read_failed", 500)
    # Every saved definition carries its full script source, so this payload
    # scales with the library — serialize it off-loop like the run views.
    return await _json_response_off_loop({"definitions": definitions})


async def api_workflow_definitions_create(request: web.Request) -> web.Response:
    """POST /api/workflows/definitions — explicitly promote a script."""
    denied = _require_dashboard_user(request, _OP_DEFINITION_CREATE)
    if denied is not None:
        return denied
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "workflow_definition_create")
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    source = body.get("source")
    if not isinstance(source, str) or not source.strip():
        return _error("source is required", "workflow_source_required", 400)
    lineage_value = body.get("derived_from")
    derived_from = _lineage(lineage_value)
    if lineage_value is not None and derived_from is None:
        return _error("derived_from is invalid", "workflow_lineage_invalid", 400)
    lineage_kwargs = {"derived_from": derived_from} if "derived_from" in body else {}
    source_format = body.get("format", "python")
    if source_format not in ("python", "task-plan"):
        return _error("format is invalid", "workflow_format_invalid", 400)
    exact_slug = body.get("exact_slug", False)
    if not isinstance(exact_slug, bool):
        return _error("exact_slug must be a boolean", "workflow_exact_slug_invalid", 400)
    try:
        out = await asyncio.to_thread(
            svc.save_definition,
            source,
            name=body.get("name", "") if isinstance(body.get("name"), str) else "",
            description=(
                body.get("description", "") if isinstance(body.get("description"), str) else ""
            ),
            slug=body.get("slug", "") if isinstance(body.get("slug"), str) else "",
            source_format=source_format,
            exact_slug=exact_slug,
            **lineage_kwargs,
        )
    except Exception:
        logger.exception("workflow definition save failed")
        return _error("could not save workflow", "workflow_definition_write_failed", 500)
    if out.get("ok"):
        return web.json_response(_redact_obj(out), status=201)
    if out.get("slug_taken"):
        return _error("that command is already a saved workflow", "workflow_slug_taken", 409)
    return web.json_response(
        {
            "error": _redact_obj(out.get("error") or "invalid workflow"),
            "errors": _redact_obj(out.get("errors") or []),
            "code": "workflow_definition_invalid",
        },
        status=400,
    )


async def api_workflow_definition_get(request: web.Request) -> web.Response:
    """GET /api/workflows/definitions/{ref} — resolve by id or slug."""
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    # The definition carries its full script source, as the list does.
    owner_denied = await require_owner_for_dashboard_caller(request, "workflow_definition_get")
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    workflow_ref = request.match_info.get("workflow_ref", "")
    try:
        definition = await asyncio.to_thread(svc.get_definition, workflow_ref)
    except Exception:
        logger.exception("workflow definition read failed")
        return _error("could not read saved workflow", "workflow_definition_read_failed", 500)
    if definition is None:
        return _error("no such saved workflow", "workflow_definition_not_found", 404)
    return await _json_response_off_loop({"definition": definition})


def _expected_id(value: Any) -> tuple[Optional[str], Optional[web.Response]]:
    """The id a dashboard request says it acts on, or a 400 for a bad one.

    Optional on PATCH and DELETE. When the ref resolves to a different id
    (a slug renamed away and taken), the service answers a 409 instead of
    writing to or removing the other workflow.
    """
    if value is None:
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, _error("expected_id must be a workflow id", "workflow_definition_invalid", 400)
    return value, None


def _builtin_error(out: dict[str, Any]) -> web.Response:
    """A write that named a built-in workflow: refused, a copy can be saved instead."""
    return _error(
        _redact_obj(out.get("error") or "a built-in workflow cannot be changed"),
        "workflow_definition_builtin",
        409,
    )


async def api_workflow_definition_update(request: web.Request) -> web.Response:
    """PATCH /api/workflows/definitions/{ref} — append a validated revision."""
    denied = _require_dashboard_user(request, _OP_DEFINITION_UPDATE)
    if denied is not None:
        return denied
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "workflow_definition_update")
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    source = body.get("source")
    expected_revision = body.get("expected_revision")
    if not isinstance(source, str) or not source.strip():
        return _error("source is required", "workflow_source_required", 400)
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        return _error("expected_revision is required", "workflow_revision_required", 400)
    expected_id, id_err = _expected_id(body.get("expected_id"))
    if id_err is not None:
        return id_err
    optional_text = {
        key: body[key] for key in ("name", "description", "slug") if isinstance(body.get(key), str)
    }
    try:
        out = await asyncio.to_thread(
            svc.update_definition,
            request.match_info.get("workflow_ref", ""),
            source=source,
            expected_revision=expected_revision,
            expected_id=expected_id,
            **optional_text,
        )
    except Exception:
        logger.exception("workflow definition update failed")
        return _error("could not update workflow", "workflow_definition_write_failed", 500)
    if out.get("ok"):
        return web.json_response(_redact_obj(out))
    if out.get("not_found"):
        return _error(
            _redact_obj(out.get("error") or "no such saved workflow"),
            "workflow_definition_not_found",
            404,
        )
    if out.get("builtin"):
        return _builtin_error(out)
    if out.get("conflict"):
        return web.json_response(
            {
                "error": _redact_obj(out.get("error") or "workflow revision conflict"),
                "code": "workflow_definition_conflict",
            },
            status=409,
        )
    return web.json_response(
        {
            "error": _redact_obj(out.get("error") or "invalid workflow"),
            "errors": _redact_obj(out.get("errors") or []),
            "code": "workflow_definition_invalid",
        },
        status=400,
    )


async def api_workflow_definition_remove(request: web.Request) -> web.Response:
    """DELETE /api/workflows/definitions/{ref} — tombstone a saved workflow.

    Owner-only, like every other library write. No agent tool or CLI reaches
    this: saved workflows are runnable, so removal stays a dashboard action.
    The record and its revisions stay on disk so lineage keeps resolving.
    """
    denied = _require_dashboard_user(request, _OP_DEFINITION_REMOVE)
    if denied is not None:
        return denied
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, _OP_DEFINITION_REMOVE)
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    workflow_ref = request.match_info.get("workflow_ref", "")
    expected_id, id_err = _expected_id(request.query.get("expected_id"))
    if id_err is not None:
        return id_err
    from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard
    from kiro_crew.workflows.guarded_remove import remove_if_unchanged

    # A card's Undo removes the workflow only at the revision its save made.
    expected = undo_guard.expected_fingerprint(request)
    try:
        if expected is None:
            out = await asyncio.to_thread(
                svc.remove_definition, workflow_ref, expected_id=expected_id
            )
        else:
            out = await asyncio.to_thread(
                lambda: remove_if_unchanged(
                    svc,
                    workflow_ref,
                    expected_id=expected_id,
                    still=lambda d: undo_guard.workflow_fingerprint(d) == expected,
                )
            )
    except Exception:
        logger.exception("workflow definition remove failed")
        _audit_authorization(
            request, _OP_DEFINITION_REMOVE, "failed", error="workflow definition remove failed"
        )
        return _error("could not remove workflow", "workflow_definition_write_failed", 500)
    if out.get("changed"):
        _audit_authorization(request, _OP_DEFINITION_REMOVE, "denied", error="changed_since_apply")
        return undo_guard.changed_since_apply()
    if out.get("conflict"):
        return _error(
            _redact_obj(out.get("error") or "workflow revision conflict"),
            "workflow_definition_conflict",
            409,
        )
    if out.get("builtin"):
        return _builtin_error(out)
    if not out.get("ok"):
        return _error("no such saved workflow", "workflow_definition_not_found", 404)
    definition = out.get("definition") or {}
    # One audit row per removal, naming the stable id the tombstone keeps.
    _audit_authorization(
        request,
        _OP_DEFINITION_REMOVE,
        "completed",
        resources=f"workflow_definition:{definition.get('id', '')}",
    )
    return web.json_response(
        _redact_obj(
            {
                "ok": True,
                "id": definition.get("id", ""),
                "removed_at": definition.get("removed_at", ""),
            }
        )
    )


async def api_workflow_definition_apps(request: web.Request) -> web.Response:
    """PUT /api/workflows/definitions/{ref}/apps — allow Crew API apps to run it, or stop.

    Body ``{"allowed": true|false, "expected_revision"?: n}``, optional ``expected_id``
    query as on remove. With ``expected_revision`` (the revision the owner saw) a newer
    current revision is 409 and nothing is allowed.
    Owner-only, like every library write: this is the owner's consent that an app
    holding ``workflows.run`` may start this workflow (``crew_api_workflows``). It
    allows the revision current now; a later revision needs the owner again.
    """
    denied = _require_dashboard_user(request, _OP_DEFINITION_APPS)
    if denied is not None:
        return denied
    # Body-scope import, as in ``api_workflow_definition_remove``.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, _OP_DEFINITION_APPS)
    if owner_denied is not None:
        return owner_denied
    # The consent is the machine owner's alone, as every other app consent is
    # (``crew_api_grant_requests._host_owner_refusal``): a Shared Crew teammate who
    # passed the gate above may not give an app this workflow.
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request

    if not is_host_owner_dashboard_request(request):
        error = "only the machine owner may allow apps to run a workflow"
        _audit_authorization(request, _OP_DEFINITION_APPS, "denied", error=error)
        return _error(error, "owner_only", 403)
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    expected_id, id_err = _expected_id(request.query.get("expected_id"))
    if id_err is not None:
        return id_err
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    allowed = body.get("allowed")
    if not isinstance(allowed, bool):
        return _error("allowed must be true or false", "workflow_apps_invalid", 400)
    expected_revision = body.get("expected_revision")
    if expected_revision is not None and (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        return _error(
            "expected_revision must be a whole number from 1", "workflow_apps_invalid", 400
        )
    workflow_ref = request.match_info.get("workflow_ref", "")
    try:
        out = await asyncio.to_thread(
            functools.partial(
                svc.set_definition_apps_allowed,
                workflow_ref,
                allowed,
                expected_id=expected_id,
                expected_revision=expected_revision,
            )
        )
    except Exception:
        logger.exception("workflow definition apps change failed")
        _audit_authorization(
            request, _OP_DEFINITION_APPS, "failed", error="workflow definition apps change failed"
        )
        return _error("could not change the workflow", "workflow_definition_write_failed", 500)
    if out.get("conflict"):
        return _error(
            _redact_obj(out.get("error") or "workflow revision conflict"),
            "workflow_definition_conflict",
            409,
        )
    if out.get("builtin"):
        return _builtin_error(out)
    if out.get("unsupported"):
        return _error(_redact_obj(out.get("error")), "workflow_apps_unsupported", 400)
    if not out.get("ok"):
        return _error("no such saved workflow", "workflow_definition_not_found", 404)
    definition = out.get("definition") or {}
    _audit_authorization(
        request,
        _OP_DEFINITION_APPS,
        "completed",
        resources=(
            f"workflow_definition:{definition.get('id', '')}"
            f" apps_allowed_revision:{definition.get(APPS_ALLOWED_KEY, 0)}"
        ),
    )
    return web.json_response(_redact_obj({"ok": True, "definition": definition}))


@launch_on_arrival
async def api_workflow_definition_run(request: web.Request) -> web.Response:
    """POST /api/workflows/definitions/{ref}/run — execute the exact saved source."""
    arrival = read_arrival(request)  # before any await, as the spawn route
    denied = _reject_app_caller(request, _OP_DEFINITION_RUN)
    if denied is not None:
        return denied
    # Owner identity is a property of a dashboard-user request: ``app == ""`` is
    # the class ``is_owner_dashboard_request`` can rule on at all. The other two
    # caller classes keep the control that already governs them -- an
    # ``X-Internal-Secret`` loopback process is admitted by the constant-time
    # secret match and reaches here with ``app`` ABSENT, and an app token is
    # confined to its manifest's declared paths by ``_enforce_app_scope``.
    if request.get("internal_auth") is not True and request.get("app") == "":
        # Body-scope import, like the sibling gates in this package
        # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
        # reaches back into sibling handler modules, so importing the helper at
        # module scope from here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "workflow_definition_run")
        if owner_denied is not None:
            return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    input_text = body.get("input", "")
    if not isinstance(input_text, str):
        return _error("input must be a string", "workflow_input_invalid", 400)
    session_key = request.headers.get("X-Session-Key", "")
    refusal = await _private_memory_refusal(request, _OP_DEFINITION_RUN)
    if refusal is not None:
        return refusal
    budget_total = body.get("budget_total")
    if isinstance(budget_total, bool) or not isinstance(budget_total, int):
        budget_total = None
    folder_id, folder_refusal = await _resolve_fallback_folder_id(
        request, str(body.get("folder") or "")
    )
    if folder_refusal is not None:
        return folder_refusal
    ref = request.match_info.get("workflow_ref", "")
    unapproved = await model_start_refusal(
        request, f"/workflow {ref} {input_text}".rstrip(), body, arrival
    )
    if unapproved is not None:
        return unapproved
    try:
        out = await _start_admitted(
            request,
            svc,
            ("definition_run", request.match_info.get("workflow_ref", ""), body),
            lambda: svc.start_definition(
                request.match_info.get("workflow_ref", ""),
                input_text=input_text,
                args=body.get("args") if isinstance(body.get("args"), dict) else {},
                author=session_key,
                session_key=session_key,
                expected_store=request.get("workflow_expected_store"),
                budget_total=budget_total,
                timeout_secs=_opt_int(body.get("timeout_secs")),
                fallback_title=_opt_title(body.get("title")),
                fallback_folder_id=folder_id,
            ),
        )
    except Exception:
        logger.exception("saved workflow start failed")
        return _error("could not start saved workflow", "workflow_definition_start_failed", 500)
    if isinstance(out, web.Response):
        return out
    if "run_id" in out:
        return web.json_response(_redact_obj(out))
    error = _redact_obj(out.get("error") or "could not start saved workflow")
    if out.get("not_found"):
        return _error(error, "workflow_definition_not_found", 404)
    if out.get("unavailable"):
        return _error(error, "workflow_executor_unavailable", 503)
    if out.get("app_disabled"):
        return _error(error, "app_disabled", 409)
    return web.json_response(
        {
            "error": error,
            "code": "workflow_definition_start_rejected",
        },
        status=409,
    )


async def api_workflow_author(request: web.Request) -> web.Response:
    """POST /api/workflows/author — NL intent → validated workflow script."""
    # The same split by caller class as ``api_workflow_run_intent``: only a
    # dashboard-user request (``app == ""``) can be judged as the owner, and an
    # ``X-Internal-Secret`` caller (the ``workflow_author`` MCP tool) arrives with
    # ``app`` ABSENT. Authoring is a model turn on the owner's account whose prompt
    # carries the owner's saved workflow sources, so the gate comes before the body.
    if request.get("internal_auth") is not True and request.get("app") == "":
        # Body-scope import: ``source_providers`` reaches back into sibling
        # handler modules, so a module-scope import here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "workflow.author")
        if owner_denied is not None:
            return owner_denied
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    intent = body.get("intent") or ""
    if not isinstance(intent, str):
        return _error("intent must be a string", "invalid_field_type", 400)
    intent = intent.strip()
    if not intent:
        return web.json_response({"error": "intent is required"}, status=400)
    redirect = await _kas_chat_redirect(request)
    if redirect is not None:
        return redirect
    author = request.headers.get("X-Session-Key", "")
    refusal = await _private_memory_refusal(request, "workflow.author")
    if refusal is not None:
        return refusal
    try:
        out = await svc.author(
            intent,
            author=author,
            expected_store=request.get("workflow_expected_store"),
            # The dashboard owner waits on the Create-draft spinner; an app token or an
            # agent's internal call does not (kiro_crew.start_priority).
            start_priority=owner_start_priority(request),
        )
    except Exception:
        logger.exception("workflow author failed")
        return _error("could not author workflow", "workflow_author_failed", 500)
    return web.json_response(_redact_obj(out))


def _opt_int(value: Any) -> Optional[int]:
    """Coerce an optional integer body field; anything unusable → None.

    None means "no override" at the service layer, which then applies its own
    default — so a malformed value can never widen or remove a run's ceiling.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _opt_str(value: Any) -> str:
    """An optional text body field; anything but a string reads as absent ("").

    ``name`` labels a run in the run list, so an object, list or number must not
    reach the service as the run's name. The fallback ``title`` has its own
    reader, :func:`_opt_title`.
    """
    return value if isinstance(value, str) else ""


def _opt_title(value: Any) -> str:
    """The fallback chat title a run asks for; an object, list or boolean reads as absent.

    Passing such a value through ``str()`` would title the chat with its repr
    (``{'a': 1}``, ``True``). A number becomes its text, since a title such as
    ``2026`` is a plausible choice.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Zero stays absent, exactly as ``str(0 or "")`` reads it.
        return str(value or "")
    return ""


def _rerun_from_index(value: Any) -> int:
    """The agent call a rerun restarts at; anything but a whole number reads as 0.

    A JSON ``true`` is a Python ``bool`` (an ``int`` subclass) and would replay
    call 0; a negative index already replays nothing, so it is clamped to 0 here
    and the rerun is labelled for the index it really ran from.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


async def _admit_workflow_run(
    request: web.Request,
    svc: Any,
    body: object,
    *,
    session_key: str | None = None,
    request_key: bool = True,
) -> Any:
    """Fair admission (Shared Crew) for a workflow run: it starts now or is refused.

    *session_key* is the admission's session when the caller names it (a Crew API app,
    whose headers say nothing trusted); else the ``X-Session-Key`` header's.
    *request_key* is ``admit_background_run``'s: False never replays on the
    request's ``Idempotency-Key``.
    """
    from kiro_crew.shared_crew.admission import OperationKind
    from kiro_crew.shared_crew.admission_entry import admit_background_run, workflow_probe

    if session_key is None:
        session_key = request.headers.get("X-Session-Key", "")
    return await admit_background_run(
        request,
        operation=OperationKind.WORKFLOW,
        session_key=session_key or "workflow",
        probe=workflow_probe(svc),
        cancel=getattr(svc, "cancel", None),
        body=body,
        request_key=request_key,
    )


async def _start_admitted(
    request: web.Request,
    svc: Any,
    body: object,
    start: Callable[[], Awaitable[dict[str, Any]]],
    *,
    session_key: str | None = None,
    request_key: bool = True,
) -> dict[str, Any] | web.Response:
    """Start a workflow run under fair admission (Shared Crew): now, or refused.

    Returns the refusal response, or the start's own result. An admitted start
    that produced no run gives its slot back. *session_key* and *request_key*
    are :func:`_admit_workflow_run`'s.
    """
    from kiro_crew.shared_crew.containment import principal_scope

    run_admission = await _admit_workflow_run(
        request, svc, body, session_key=session_key, request_key=request_key
    )
    if run_admission.rejected:
        return run_admission.refusal_response()
    if run_admission.replayed:
        from kiro_crew.shared_crew.admission_entry import background_replay_response

        return background_replay_response(run_admission)
    try:
        with principal_scope(None if run_admission.work is None else run_admission.work.budget_key):
            out = await start()
    except BaseException:
        await run_admission.abandon()
        raise
    if "run_id" in out:
        await run_admission.attach_child(
            str(out["run_id"]), also=_workflow_worker_keys(str(out["run_id"]))
        )
    else:
        await run_admission.abandon()
    return out


@launch_on_arrival
async def api_workflow_run(request: web.Request) -> web.Response:
    """POST /api/workflows/run — launch a background run, return its run_id."""
    arrival = read_arrival(request)  # before any await, as the spawn route
    # Owner identity is a property of a dashboard-user request: ``app == ""`` is
    # the class ``is_owner_dashboard_request`` can rule on at all. The other two
    # caller classes keep the control that already governs them -- an
    # ``X-Internal-Secret`` loopback process is admitted by the constant-time
    # secret match and reaches here with ``app`` ABSENT, and an app token is
    # confined to its manifest's declared paths by ``_enforce_app_scope``.
    if request.get("internal_auth") is not True and request.get("app") == "":
        # Body-scope import, like the sibling gates in this package
        # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
        # reaches back into sibling handler modules, so importing the helper at
        # module scope from here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "workflow.run")
        if owner_denied is not None:
            return owner_denied
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    source = body.get("source", "")
    if not isinstance(source, str) or not source.strip():
        return web.json_response({"error": "source is required"}, status=400)
    redirect = await _kas_chat_redirect(request)
    if redirect is not None:
        return redirect
    # ``_opt_int``, not a bare int check: JSON ``true``/``false`` arrive as a
    # Python ``bool``, an ``int`` subclass, and a ceiling of 1 or 0 ends the run
    # at its first agent call.
    budget_total = _opt_int(body.get("budget_total"))
    refusal = await _private_memory_refusal(request, "workflow.run")
    if refusal is not None:
        return refusal
    # Resolve the opt-in fallback folder to an EXISTING folder id BEFORE
    # admission reserves capacity, so an unresolvable folder returns 400 without
    # leaving an ADMITTED record behind (the sibling handlers resolve before
    # admission/start for the same reason).
    folder_id, folder_refusal = await _resolve_fallback_folder_id(
        request, str(body.get("folder") or "")
    )
    if folder_refusal is not None:
        return folder_refusal
    unapproved = await model_start_refusal(request, source, body, arrival)
    if unapproved is not None:
        return unapproved
    from kiro_crew.shared_crew.containment import principal_scope

    run_admission = await _admit_workflow_run(request, svc, body)
    if run_admission.rejected:
        return run_admission.refusal_response()
    if run_admission.replayed:
        from kiro_crew.shared_crew.admission_entry import background_replay_response

        return background_replay_response(run_admission)
    try:
        with principal_scope(None if run_admission.work is None else run_admission.work.budget_key):
            out = await svc.start(
                source,
                name=_opt_str(body.get("name")),
                args=body.get("args") if isinstance(body.get("args"), dict) else {},
                author=request.headers.get("X-Session-Key", ""),
                session_key=request.headers.get("X-Session-Key", ""),
                expected_store=request.get("workflow_expected_store"),
                budget_total=budget_total,
                timeout_secs=_opt_int(body.get("timeout_secs")),
                fallback_title=_opt_title(body.get("title")),
                fallback_folder_id=folder_id,
            )
    except Exception:
        logger.exception("workflow run failed")
        await run_admission.abandon()
        return _error("could not start workflow", "workflow_run_failed", 500)
    if "run_id" in out:
        await run_admission.attach_child(
            str(out["run_id"]), also=_workflow_worker_keys(str(out["run_id"]))
        )
    else:
        await run_admission.abandon()
    status = 200 if "run_id" in out else 400
    return web.json_response(_redact_obj(out), status=status)


async def _kas_chat_redirect(request: web.Request) -> web.Response | None:
    """Refuse a NEW Crew script from a chat whose model holds KAS's run_workflow.

    Two engines offered to one model is the confusion ``agent.kas_workflows``
    exists to end: in such a chat a new workflow is a KAS run. The model holds it
    while the chat's live session is the KAS session started or loaded with the
    workflow tools (``has_kas_workflows``) and the switch is still on; otherwise the
    new workflow is Crew's own, as on main. Only authoring is refused -- a saved
    Crew workflow (``/definitions/{ref}/run``) still runs. The header only ever
    narrows what its caller may do, so a forged one refuses nobody but the forger.
    """
    from kiro_crew.kas_workflows.chat import (
        AUTHOR_REDIRECT,
        chat_workflows_enabled,
        has_kas_workflows,
    )

    session_key = request.headers.get("X-Session-Key", "")
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    provider = sessions.get_provider(session_key) if session_key and sessions is not None else None
    if not has_kas_workflows(session_key, provider):
        return None
    # The switch's fallback reads config.json: off the loop.
    if not await asyncio.to_thread(chat_workflows_enabled):
        return None
    return web.json_response(
        {"error": AUTHOR_REDIRECT, "code": "kas_workflows_in_chat"}, status=409
    )


@launch_on_arrival
async def api_workflow_run_intent(request: web.Request) -> web.Response:
    """POST /api/workflows/run_intent — launch a run that authors itself.

    Returns a run_id IMMEDIATELY; the NL intent is turned into a script inside the
    background run (a visible "Authoring" phase) so the slow model call never
    blocks this request (no 30s synchronous-author timeout).
    """
    arrival = read_arrival(request)  # before any await, as the spawn route
    # Owner identity is a property of a dashboard-user request: ``app == ""`` is
    # the class ``is_owner_dashboard_request`` can rule on at all. The other two
    # caller classes keep the control that already governs them -- an
    # ``X-Internal-Secret`` loopback process is admitted by the constant-time
    # secret match and reaches here with ``app`` ABSENT, and an app token is
    # confined to its manifest's declared paths by ``_enforce_app_scope``.
    if request.get("internal_auth") is not True and request.get("app") == "":
        # Body-scope import, like the sibling gates in this package
        # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
        # reaches back into sibling handler modules, so importing the helper at
        # module scope from here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "workflow.run_intent")
        if owner_denied is not None:
            return owner_denied
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    intent = body.get("intent") or ""
    if not isinstance(intent, str):
        return _error("intent must be a string", "invalid_field_type", 400)
    intent = intent.strip()
    if not intent:
        return web.json_response({"error": "intent is required"}, status=400)
    redirect = await _kas_chat_redirect(request)
    if redirect is not None:
        return redirect
    # ``_opt_int``, not a bare int check: JSON ``true``/``false`` arrive as a
    # Python ``bool``, an ``int`` subclass, and a ceiling of 1 or 0 ends the run
    # at its first agent call.
    budget_total = _opt_int(body.get("budget_total"))
    refusal = await _private_memory_refusal(request, "workflow.run_intent")
    if refusal is not None:
        return refusal
    folder_id, folder_refusal = await _resolve_fallback_folder_id(
        request, str(body.get("folder") or "")
    )
    if folder_refusal is not None:
        return folder_refusal
    unapproved = await model_start_refusal(request, intent, body, arrival)
    if unapproved is not None:
        return unapproved
    try:
        out = await _start_admitted(
            request,
            svc,
            body,
            lambda: svc.start_from_intent(
                intent,
                name=_opt_str(body.get("name")),
                args=body.get("args") if isinstance(body.get("args"), dict) else {},
                author=request.headers.get("X-Session-Key", ""),
                session_key=request.headers.get("X-Session-Key", ""),
                expected_store=request.get("workflow_expected_store"),
                budget_total=budget_total,
                timeout_secs=_opt_int(body.get("timeout_secs")),
                fallback_title=_opt_title(body.get("title")),
                fallback_folder_id=folder_id,
            ),
        )
    except Exception:
        logger.exception("workflow run_intent failed")
        return _error("could not start workflow", "workflow_run_intent_failed", 500)
    if isinstance(out, web.Response):
        return out
    status = 200 if "run_id" in out else 400
    return web.json_response(_redact_obj(out), status=status)


async def api_workflow_engine(request: web.Request) -> web.Response:
    """GET /api/workflows/engine — which engine owns workflows on this gateway.

    ``crew`` is Crew's own engine; ``kas`` means the selected harness brings its
    own AND the operator opted in (``agent.kas_workflows``), so the dashboard may
    offer its recipe library and runs. The answer folds the single opt-in in, so
    ``kas`` reports only when the surfaces should actually render; the raw
    ``backend``, the ``kas_workflows`` switch value and ``kas_backend`` (whether
    the backend COULD serve KAS workflows) ride along so the settings UI can
    explain whether the switch has any effect on this backend. ``kas_held_runs``
    says a run started before the switch went off has not ended, so the chat page
    keeps reading the runs and offering Stop, which those routes still serve
    (``handlers.kas_workflows._refusal``).
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.kas_workflows.engine import (
        ENGINE_CREW,
        ENGINE_KAS,
        backend_brings_kas_workflows,
        kas_workflows_enabled,
        unfinished_run_held_while_off,
    )

    config = await asyncio.to_thread(KiroCrewConfig.load)
    backend = config.agent.acp_backend
    enabled = kas_workflows_enabled(config)
    return web.json_response(
        {
            "engine": ENGINE_KAS if enabled else ENGINE_CREW,
            "backend": backend,
            # Whether the backend could serve KAS workflows at all (capability,
            # independent of the opt-in): lets the UI say the switch has no
            # effect until the backend is Kiro Agent.
            "kas_backend": backend_brings_kas_workflows(backend),
            # The single opt-in's stored value (``agent.kas_workflows``): the
            # settings toggle reflects this even off a Kiro Agent backend.
            "kas_workflows": bool(getattr(config.agent, "kas_workflows", False)),
            # The switch is off and a run has not ended: view and Stop only.
            "kas_held_runs": unfinished_run_held_while_off(config),
        }
    )


async def api_workflow_runs(request: web.Request) -> web.Response:
    """GET /api/workflows/runs — list runs (compact, newest first).

    Compact means no event bodies, no source, and no result payloads — the
    detail endpoint (``GET /api/workflows/runs/{id}``) carries the result.
    """
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    refusal = await _private_memory_refusal(request, "workflow.list")
    if refusal is not None:
        return refusal
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    # Refused once here rather than once per run in the scope check below.
    owner_denied = await require_owner_for_dashboard_caller(request, "workflow.list")
    if owner_denied is not None:
        return owner_denied
    runs = []
    for snapshot in svc.list_runs():
        if await _run_scope_refusal(request, snapshot["run_id"]) is None:
            runs.append(snapshot)
    return await _json_response_off_loop({"runs": runs})


async def api_workflow_run_get(request: web.Request) -> web.Response:
    """GET /api/workflows/runs/{id} — full run snapshot incl. events."""
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    run_id = request.match_info.get("run_id", "")
    refusal = await _run_scope_refusal(request, run_id)
    if refusal is not None:
        return refusal
    snap = svc.result(run_id)
    if snap is None:
        return web.json_response({"error": "no such run"}, status=404)
    # Predicting the shape means parsing the script, and only Graph mode draws it. The
    # tree view polls this endpoint every couple of seconds, so the parse is opt-in
    # rather than something every poll pays for.
    if request.query.get("plan") in ("1", "true", "yes"):
        snap = await _with_plan(snap)
    return await _json_response_off_loop(snap)


async def api_workflow_step_transcript(request: web.Request) -> web.Response:
    """GET /api/workflows/runs/{id}/agents/{agent_id}/transcript — one step's kept transcript.

    The run page's read-only step view (``workflows.step_transcripts``). The owner's
    or a teammate's dashboard only: a step's reasoning is for the person, never an
    agent or an app (as a sub-agent card's thinking is). 404 once the run left the
    registry or when nothing was kept for the step; a step the table let go reads back
    empty and marked ``dropped``.
    """
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "workflow.step_transcript")
    if owner_denied is not None:
        return owner_denied
    run_id = request.match_info.get("run_id", "")
    refusal = await _run_scope_refusal(request, run_id)
    if refusal is not None:
        return refusal
    kept = step_transcript(run_id, request.match_info.get("agent_id", ""))
    if svc.registry.get(run_id) is None or kept is None:
        return _error("no transcript kept for this step", "workflow_step_transcript_missing", 404)
    return await _json_response_off_loop(kept.snapshot())


async def _with_plan(snap: dict[str, Any]) -> dict[str, Any]:
    """``snap`` plus a ``plan``: what the script SAYS it will do, if that is readable.

    Asked for by ``?plan=1``. The graph view draws the plan behind the run, so it is
    derived here rather than in the browser — predicting the shape means parsing
    Python, and the source is already on this endpoint. ``plan`` is ABSENT, never null,
    when the source yields none (no ``workflow(ctx)`` entrypoint, unparseable, or a
    task-plan source), so the UI can tell "no plan" from "an empty plan".

    A copy is returned; ``snap`` belongs to the live registry and is not mutated. The
    parse runs on a worker thread for the same reason the serialization below does: a
    script may be up to ``MAX_SCRIPT_BYTES``, and nothing that scales with stored data
    belongs on the single-threaded loop.
    """
    source = snap.get("source")
    if not isinstance(source, str) or not source.strip():
        return snap
    try:
        plan = await asyncio.to_thread(plan_from_source, source)
    except Exception:
        # A preview is decoration on a snapshot the caller asked for. Nothing about a
        # failure to predict the shape justifies failing the run's own record.
        logger.exception("workflow plan preview failed for run %s", snap.get("run_id"))
        return snap
    if plan is None:
        return snap
    return {**snap, "plan": plan}


async def api_workflow_run_promote(request: web.Request) -> web.Response:
    """POST /api/workflows/runs/{id}/promote — save the original completed source."""
    denied = _require_dashboard_user(request, _OP_DEFINITION_PROMOTE)
    if denied is not None:
        return denied
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "workflow_definition_promote")
    if owner_denied is not None:
        return owner_denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    # Default cap: the body is fixed metadata fields (name, description, slug);
    # the promoted source comes from the completed run, not this request.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    run_id = request.match_info.get("run_id", "")
    try:
        out = await svc.promote_run_definition(
            run_id,
            name=body.get("name", "") if isinstance(body.get("name"), str) else "",
            description=(
                body.get("description", "") if isinstance(body.get("description"), str) else ""
            ),
            slug=body.get("slug", "") if isinstance(body.get("slug"), str) else "",
        )
    except Exception:
        logger.exception("workflow run promotion failed")
        return _error("could not save workflow", "workflow_definition_write_failed", 500)
    if out.get("ok"):
        return web.json_response(_redact_obj(out), status=201)
    if out.get("not_found"):
        return _error("no such workflow run", "workflow_run_not_found", 404)
    if out.get("not_finished"):
        return _error("workflow run is not finished", "workflow_run_not_finished", 409)
    if out.get("source_not_original"):
        return _error(
            "original workflow source is no longer available",
            "workflow_run_source_not_original",
            409,
        )
    return web.json_response(
        {
            "error": _redact_obj(out.get("error") or "invalid workflow"),
            "errors": _redact_obj(out.get("errors") or []),
            "code": "workflow_definition_invalid",
        },
        status=400,
    )


async def _owner_library_writer(request: web.Request, operation: str) -> Optional[web.Response]:
    """Refuse anyone but the dashboard owner, as the library's other write routes do."""
    denied = _require_dashboard_user(request, operation)
    if denied is not None:
        return denied
    # Body-scope import: see ``api_workflow_run_promote``.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    return await require_owner_dashboard_request(request, operation)


def _run_update_refusal(out: dict[str, Any]) -> web.Response:
    """The response for a refused run-to-revision preview or update."""
    statuses: tuple[tuple[str, str, int], ...] = (
        ("not_found", "workflow_run_not_found", 404),
        ("definition_not_found", "workflow_definition_not_found", 404),
        ("already_saved", "workflow_run_already_saved", 409),
        ("not_finished", "workflow_run_not_finished", 409),
        ("source_not_original", "workflow_run_source_not_original", 409),
        ("source_changed", "workflow_run_source_changed", 409),
        ("conflict", "workflow_definition_conflict", 409),
        ("builtin", "workflow_definition_builtin", 409),
        ("unchanged", "workflow_definition_unchanged", 400),
        ("format_mismatch", "workflow_definition_format_mismatch", 400),
    )
    for flag, code, status in statuses:
        if out.get(flag):
            return _error(_redact_obj(out.get("error") or code), code, status)
    return web.json_response(
        {
            "error": _redact_obj(out.get("error") or "invalid workflow"),
            "errors": _redact_obj(out.get("errors") or []),
            "code": "workflow_definition_invalid",
        },
        status=400,
    )


async def api_workflow_run_update_preview(request: web.Request) -> web.Response:
    """GET /api/workflows/runs/{id}/update-definition?workflow= — what an update would do.

    Without ``workflow`` the target is suggested from the run (``target`` may then
    be ``null``). The diff is uncapped: it goes to the owner's dialog, not a card.
    ``run_source_sha256`` is what the update must send back.
    """
    denied = await _owner_library_writer(request, _OP_DEFINITION_UPDATE_PREVIEW)
    if denied is not None:
        return denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    run_id = request.match_info.get("run_id", "")
    workflow_ref = (request.query.get("workflow") or "").strip()
    try:
        out = await svc.preview_run_definition_update(run_id, workflow_ref)
    except Exception:
        logger.exception("workflow run update preview failed")
        return _error("could not read saved workflow", "workflow_definition_read_failed", 500)
    if not out.get("ok"):
        return _run_update_refusal(out)
    from kiro_crew.dashboard.change_cards import workflow_source_diff

    diff = ""
    if out["target"] is not None and not out["unchanged"] and not out["format_mismatch"]:
        # Matching without autojunk can take seconds on thousands of identical lines.
        diff = await asyncio.to_thread(
            workflow_source_diff, out["target_source"], out["run_source"]
        )
    return await _json_response_off_loop(
        {
            "target": out["target"],
            "diff": diff,
            "unchanged": out["unchanged"],
            "format_mismatch": out["format_mismatch"],
            "run_source_sha256": out["run_source_sha256"],
        }
    )


async def api_workflow_run_update_definition(request: web.Request) -> web.Response:
    """POST /api/workflows/runs/{id}/update-definition — append the run as a revision."""
    denied = await _owner_library_writer(request, _OP_DEFINITION_UPDATE)
    if denied is not None:
        return denied
    svc = _svc(request)
    if svc is None:
        return _error("workflows not available", "workflows_unavailable", 503)
    # Default cap: the body names a definition, a revision and a digest; the
    # source an update appends comes from the completed run, not this request.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    workflow_ref = body.get("workflow")
    expected_revision = body.get("expected_revision")
    expected_sha = body.get("expected_source_sha256")
    if not isinstance(workflow_ref, str) or not workflow_ref.strip():
        return _error("workflow is required", "workflow_ref_required", 400)
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        return _error("expected_revision is required", "workflow_revision_required", 400)
    if not isinstance(expected_sha, str) or not expected_sha:
        return _error("expected_source_sha256 is required", "workflow_source_sha256_required", 400)
    try:
        out = await svc.update_run_definition(
            request.match_info.get("run_id", ""),
            workflow_ref.strip(),
            expected_revision=expected_revision,
            expected_source_sha256=expected_sha,
        )
    except Exception:
        logger.exception("workflow run update failed")
        return _error("could not update workflow", "workflow_definition_write_failed", 500)
    if out.get("ok"):
        # The definition carries every revision's source, so serialize off-loop.
        return await _json_response_off_loop(out)
    return _run_update_refusal(out)


async def api_workflow_run_cancel(request: web.Request) -> web.Response:
    """POST /api/workflows/runs/{id}/cancel — request cancellation."""
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    run_id = request.match_info.get("run_id", "")
    refusal = await _run_scope_refusal(request, run_id, cancelling=True)
    if refusal is not None:
        return refusal
    cancelled = await svc.cancel(run_id)
    return web.json_response({"run_id": run_id, "cancelled": cancelled})


def _rerun_chat(request: web.Request) -> str | None:
    """The session the prior run of a rerun started from, which the dashboard's rerun
    reports to (``WorkflowService.rerun_subtree``), or ``None`` for no such run."""
    registry = getattr(_svc(request), "registry", None)
    prior = registry.get(request.match_info.get("run_id", "")) if registry is not None else None
    return None if prior is None else str(getattr(prior, "session_key", "") or "")


@functools.partial(launch_on_arrival, noted=_rerun_chat)
async def api_workflow_run_rerun(request: web.Request) -> web.Response:
    """POST /api/workflows/runs/{id}/rerun — restart, replaying the prefix."""
    arrival = read_arrival(request)  # before any await, as the spawn route
    # A rerun launches a new run under the prior run's origin session, optionally
    # with an edited script, so it is gated like the other launch routes above.
    if request.get("internal_auth") is not True and request.get("app") == "":
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "workflow.rerun")
        if owner_denied is not None:
            return owner_denied
    svc = _svc(request)
    if svc is None:
        return web.json_response({"error": "workflows not available"}, status=503)
    run_id = request.match_info.get("run_id", "")
    # allow_absent: every field defaults, so a bodyless rerun replays from index 0.
    body, body_err = await read_bounded_json(request, max_bytes=None, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    from_index = _rerun_from_index(body.get("from_index", 0))
    # Optional edited script: review → tweak → rerun with the edited source.
    edited_source = body.get("source")
    if not isinstance(edited_source, str):
        edited_source = None
    refusal = await _run_scope_refusal(request, run_id)
    if refusal is not None:
        return refusal
    asked = f"{run_id} from call {from_index}" + (f": {edited_source}" if edited_source else "")
    unapproved = await model_start_refusal(
        request, asked, body, arrival, tool="workflow_rerun_subtree"
    )
    if unapproved is not None:
        return unapproved
    try:
        out = await _start_admitted(
            request,
            svc,
            ("rerun", run_id, body),
            lambda: svc.rerun_subtree(
                run_id,
                from_index,
                source=edited_source,
                caller_session=request.headers.get("X-Session-Key", ""),
                owner=request.get("app") == "" and request.get("internal_auth") is not True,
            ),
        )
    except Exception:
        logger.exception("workflow rerun failed")
        return _error("could not rerun workflow", "workflow_rerun_failed", 500)
    if isinstance(out, web.Response):
        return out
    # 400 on validation error (bad edited script), 404 when the run is missing.
    if "run_id" in out:
        status = 200
    elif out.get("errors"):
        status = 400
    else:
        status = 404
    return web.json_response(_redact_obj(out), status=status)
