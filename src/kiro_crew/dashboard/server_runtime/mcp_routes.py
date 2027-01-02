"""The MCP tool route table both gateway entrypoints mount.

With the deferred binders that register an optional subsystem's route without importing
its module on the gateway boot path.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from importlib import import_module
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        api_artifact_asset,
        api_artifact_comments,
        api_artifact_delete,
        api_artifact_delete_comment,
        api_artifact_detail,
        api_artifact_docx,
        api_artifact_edit_comment,
        api_artifact_events,
        api_artifact_folder_create,
        api_artifact_folder_delete,
        api_artifact_folder_update,
        api_artifact_folders,
        api_artifact_mark_review,
        api_artifact_materialize,
        api_artifact_overwrite_remote,
        api_artifact_post_comment,
        api_artifact_publish,
        api_artifact_publish_providers,
        api_artifact_pull_latest,
        api_artifact_record_event,
        api_artifact_refresh_sharing,
        api_artifact_relocate,
        api_artifact_reopen_comment,
        api_artifact_reply_comment,
        api_artifact_reprobe_notice,
        api_artifact_resolve_comment,
        api_artifact_session_docs,
        api_artifact_set_folder,
        api_artifact_set_pinned,
        api_artifact_settle_blank,
        api_artifact_unpublish,
        api_artifact_update,
        api_artifact_update_sharing,
        api_artifact_upstream_status,
        api_artifact_version_detail,
        api_artifact_versions,
        api_artifacts_create,
        api_artifacts_list,
        api_remote_artifact_comments,
        api_remote_artifact_delete_comment,
        api_remote_artifact_get,
        api_remote_artifact_mark_review,
        api_remote_artifact_post_comment,
        api_remote_artifact_reply_comment,
        api_remote_artifacts_browse,
        api_remote_artifacts_clone,
        api_remote_artifacts_fork,
        handlers,
        setup_spawn_resume_routes,
    )


def _deferred(module_name: str, handler_name: str) -> Callable:
    """Bind a route without importing its handler module at gateway boot.

    The boot-path rule forbids an eager import of an OPTIONAL subsystem inside
    ``_register_mcp_routes``: it runs on every gateway launch before the socket
    binds, so an operator who never enables the feature still pays to load it, and
    for a feature-flagged subsystem the import precedes its own gate. Route
    registration at boot is fine -- only the import moves to first request.

    Both original callers wanted exactly this and differed only in which module they
    named, so the module is a parameter rather than a second copy of the closure:

    * ``session_control`` -- feature-flagged (``agent.session_control``), with the
      enabled check inside the handler.
    * ``agent_panel`` -- the crew webview store, whose MCP server ships gated off
      (``opt_in``) and which most installs never publish to.
    * ``mcp_apps`` -- feature-flagged (``mcp_gateway.apps_enabled``); its module
      scope imports the gateway backend, which must never load on dashboard boot.

    ``module_name`` is a submodule of ``kiro_crew.dashboard.handlers``, not a
    dotted path, so this cannot be pointed at an arbitrary module.
    """

    async def _route(request: web.Request) -> web.StreamResponse:
        module = import_module(f"kiro_crew.dashboard.handlers.{module_name}")
        handler = getattr(module, handler_name)
        return await handler(request)

    _route.__name__ = handler_name
    return _route


def _deferred_work_ledger(handler_name: str) -> Callable:
    """Bind a work-ledger route without importing the subsystem at boot.

    Same shape and same reason as the session-control routes :func:`_deferred` binds: the four
    handlers belong to ``kirocrew-work``, an opt-in MCP server, so they are an
    optional subsystem and a module-level import would be an eager one. Route
    registration itself is allowed at boot; only the import moves to first request,
    so a session that is neither a conductor nor a worker never pays for loading it.
    """

    async def _route(request: web.Request) -> web.StreamResponse:
        from kiro_crew.dashboard.handlers import work_ledger

        handler = getattr(work_ledger, handler_name)
        return await handler(request)

    _route.__name__ = handler_name
    return _route


def _deferred_instances(handler_name: str) -> Callable:
    """Bind a crew-scoped session-read route without importing the peer module at boot.

    Same shape and same reason as :func:`_deferred_work_ledger`. The three
    ``/api/crew-sessions/*`` handlers live in the ``handlers_instances`` facade
    family, a sibling of the ``handlers`` package rather than a submodule of it, so
    :func:`_deferred` cannot name it. The dashboard entrypoint imports that family
    eagerly for its connections routes; the headless ``--slack-only`` entrypoint does
    not, and this binder keeps it that way until the first crew read arrives. The
    handler is read through the FACADE, not its owner module, so a test that patches
    ``handlers_instances.<name>`` reaches the route like every other instances route.
    """

    async def _route(request: web.Request) -> web.StreamResponse:
        from kiro_crew.dashboard import handlers_instances

        handler = getattr(handlers_instances, handler_name)
        return await handler(request)

    _route.__name__ = handler_name
    return _route


def _register_mcp_routes(app: web.Application) -> None:
    """Register API routes used by MCP tools (spawn, lessons, crons, etc.)."""
    # Both entrypoints register this table, so both start reading the conductor mode
    # pause file off-loop at startup; the hook returns at once.
    from kiro_crew import crew_pause, mcp_listing_gateway, worker_ended

    app.on_startup.append(crew_pause.startup_preload)
    # The same for the workers a person stopped or closed before the restart.
    app.on_startup.append(worker_ended.startup_load)
    # The same shape: the listing relay's code stamp is read off-loop at startup, and
    # until it is in, a server that asks builds its own list.
    app.on_startup.append(mcp_listing_gateway.startup_stamp)
    # The runtime fabric's routes and hooks: main has none, so with the switch off
    # (frozen before the app is built) they are not registered.
    from kiro_crew.edition_locks import runtime_fabric_on

    fabric = runtime_fabric_on()
    # The workers a restart brings back are read from their bindings off-loop, so
    # their frames stay quiet from the first turn (``quiet_workers``).
    if fabric:
        from kiro_crew import fabric_slots_push
        from kiro_crew.dashboard import quiet_workers

        app.on_startup.append(quiet_workers.startup_seed)
        # A page has an answered change on its chat's row: the list in flight keeps it.
        app.on_response_prepare.append(fabric_slots_push.note_answer)
    app.router.add_post("/api/spawn", handlers.api_spawn)
    app.router.add_post("/api/spawn/lost", handlers.api_spawn_lost)
    app.router.add_post("/api/spawn/mark-collected", handlers.api_spawn_mark_collected)
    # MCP Apps (SEP-1865): embedded app iframe -> gateway tool callback.
    app.router.add_post("/api/mcp-apps/call", _deferred("mcp_apps", "api_mcp_apps_call"))
    app.router.add_post("/api/mcp-apps/message", _deferred("mcp_apps", "api_mcp_apps_message"))
    # A claimed app's render payload again, for a reload or an unattended turn.
    app.router.add_post("/api/mcp-apps/rebuild", _deferred("mcp_apps", "api_mcp_apps_rebuild"))
    app.router.add_get("/api/spawn", handlers.api_spawn_list)
    app.router.add_post("/api/spawn/stop-all", handlers.api_spawn_stop_all)
    # Fairness: the resume-hold, lanes and adaptive routes
    # (``handlers/spawn_resume.py``), registered before ``{agent_id}`` so
    # ``/api/spawn/lanes`` and ``/api/spawn/adaptive`` are not read as run ids.
    setup_spawn_resume_routes(app)
    # The caller's own memory footprint, for ``resource_status``; a literal
    # segment, so it too precedes ``{agent_id}``.
    app.router.add_get(
        "/api/spawn/session-memory",
        _deferred("session_memory_scope", "api_spawn_session_memory"),
    )
    app.router.add_get("/api/spawn/{agent_id}", handlers.api_spawn_status)
    app.router.add_delete("/api/spawn/{agent_id}", handlers.api_spawn_delete)
    app.router.add_post("/api/spawn/{agent_id}/retry", handlers.api_spawn_retry)
    app.router.add_post("/api/spawn/{agent_id}/continue", handlers.api_spawn_continue)
    app.router.add_post("/api/spawn/{agent_id}/steer", handlers.api_spawn_steer)
    app.router.add_post("/api/spawn/{agent_id}/release", handlers.api_spawn_release)
    # The conversation tools' question before a transcript read; a session a Slack
    # shared user drives is refused it (dashboard/shared_turn.py). MCP-only.
    from kiro_crew.dashboard.shared_turn import HISTORY_ACCESS_PATH, api_history_access

    app.router.add_post(HISTORY_ACCESS_PATH, api_history_access)
    app.router.add_get("/api/lessons", handlers.api_lessons)
    app.router.add_post("/api/lessons", handlers.api_lessons_create)
    app.router.add_delete("/api/lessons", handlers.api_lessons_delete)
    app.router.add_patch("/api/lessons", handlers.api_lessons_update)
    app.router.add_put("/api/lessons/trigger", handlers.api_lessons_trigger)
    # MCP resource subscriptions (rfc-mcp-resource-subscriptions §4.9.3): feature-
    # flagged, so the handlers module loads on first request, never at boot.
    app.router.add_get(
        "/api/resource-subscriptions",
        _deferred("resource_subscriptions", "api_resource_subscriptions_list"),
    )
    app.router.add_post(
        "/api/resource-subscriptions",
        _deferred("resource_subscriptions", "api_resource_subscribe"),
    )
    app.router.add_post(
        "/api/resource-subscriptions/remove",
        _deferred("resource_subscriptions", "api_resource_unsubscribe"),
    )
    app.router.add_post(
        "/api/resource-subscriptions/operator",
        _deferred("resource_subscriptions", "api_resource_subscriptions_operator"),
    )
    # A session's webhook connections to itself (the ``webhook_connection`` tool).
    app.router.add_get(
        "/api/webhook-connections", _deferred("webhook_connections", "api_webhook_connections_list")
    )
    app.router.add_post(
        "/api/webhook-connections",
        _deferred("webhook_connections", "api_webhook_connection_create"),
    )
    app.router.add_post(
        "/api/webhook-connections/rotate",
        _deferred("webhook_connections", "api_webhook_connection_rotate"),
    )
    app.router.add_post(
        "/api/webhook-connections/remove",
        _deferred("webhook_connections", "api_webhook_connection_remove"),
    )
    app.router.add_get("/api/session-ledger", handlers.api_session_ledger_get)
    app.router.add_post("/api/session-ledger/record", handlers.api_session_ledger_record)
    app.router.add_get("/api/work-ledger", _deferred_work_ledger("api_work_ledger_get"))
    app.router.add_post("/api/work-ledger/record", _deferred_work_ledger("api_work_ledger_record"))
    # The runtime fabric's two routes (the batch dispatch and work_grant_mcp): main has
    # neither, so with the switch off (frozen before the app is built) they are not
    # registered, and a caller gets what main answers for any path it does not have.
    if fabric:
        app.router.add_post(
            "/api/work-ledger/dispatch", _deferred_work_ledger("api_work_dispatch_batch")
        )
    app.router.add_get("/api/work-ledger/brief", _deferred_work_ledger("api_work_brief"))
    app.router.add_get(
        "/api/work-ledger/accept-eval", _deferred_work_ledger("api_work_ledger_accept_eval")
    )
    app.router.add_post("/api/work-ledger/report", _deferred_work_ledger("api_work_report"))
    # work_grant_mcp: a conductor adds servers to its bound worker (handlers/work_grant_mcp.py).
    if fabric:
        app.router.add_post(
            "/api/work-ledger/grant-mcp", _deferred("work_grant_mcp", "api_work_grant_mcp")
        )
    app.router.add_post(
        "/api/work-ledger/rebuild", _deferred_work_ledger("api_work_ledger_rebuild")
    )
    # Mediated-secret egress (kirocrew-secrets MCP tool). Both are MCP-only, loopback
    # + gateway-IPC-secret callers — no browser posts to them (they are in
    # ``_STRICT_INTERNAL_API_PATHS``). The capability endpoint redeems the single-use
    # approval grant; the request endpoint does the host-side vault read + SSRF-pinned
    # egress and always withholds the origin's response.
    app.router.add_post(
        "/api/mediated-secret-capability",
        _deferred("mediated_secrets", "api_mediated_secret_capability"),
    )
    app.router.add_post(
        "/api/mediated-secret-request",
        _deferred("mediated_secrets", "api_mediated_secret_request"),
    )
    # Crew-owned Connection proxy (``dashboard.feature_previews.crew_oauth``): the in-session
    # stdio bridge's only peer. Strict internal, Unix-socket only, off by default.
    _connection_proxy = _deferred("connection_proxy", "api_connection_proxy")
    app.router.add_post("/api/connection-proxy", _connection_proxy)
    app.router.add_delete("/api/connection-proxy", _connection_proxy)
    # A remote MCP server shared by every agent runtime of this gateway: a runtime's
    # stdio bridge is its only caller. Strict internal, Unix-socket only.
    _remote_mcp_share = _deferred("remote_mcp_share", "api_remote_mcp_share")
    app.router.add_post("/api/remote-mcp-share", _remote_mcp_share)
    app.router.add_delete("/api/remote-mcp-share", _remote_mcp_share)

    async def _close_remote_shares(_app: web.Application) -> None:
        # End each shared session at shutdown, so its server frees the slot. Only when
        # a share was made: a gateway that never shared imports nothing here.
        import sys

        share = sys.modules.get("kiro_crew.mcp_gateway.remote_share")
        if share is not None:
            await share.close_all()

    app.on_cleanup.append(_close_remote_shares)
    # The ``aws_access`` tool's gateway leg: strict internal, the caller's attested
    # session only. It answers only against an approval the permission gate recorded.
    app.router.add_post("/api/aws-access", _deferred("aws_access", "api_aws_access"))
    # The ``permissions`` tool's gateway leg: strict internal, the caller's attested
    # session only. It answers a card request only for a turn the owner's own Slack
    # message opened; the owner's press on the card is what stores anything.
    app.router.add_post("/api/slack/permissions", _deferred("permissions", "api_slack_permissions"))
    # The schedule tools' gateway leg: strict internal, the caller's attested chat only.
    app.router.add_post("/api/automation", _deferred("automation", "api_automation"))
    # The ``pinned_memory`` tool's gateway leg: strict internal, the caller's
    # attested session only.
    app.router.add_post("/api/pinned-memory", _deferred("pinned_memory", "api_pinned_memory"))
    # The ``memory_rate`` tool's gateway leg: strict internal, the caller's own
    # session, gated as a memory write (handlers/memory_rate.py).
    app.router.add_post("/api/memory/rate", _deferred("memory_rate", "api_memory_rate"))
    # The ``submit_result`` tool's gateway leg: the result of the caller's own
    # ``json_schema`` turn of ``POST /v1/responses``. Strict internal, attested session.
    app.router.add_post(
        "/api/crew-api/turn-result",
        _deferred("crew_api_turn_result", "api_crew_api_turn_result"),
    )
    # The desktop agent's session tools' gateway legs: strict internal, a desktop agent
    # chat's attested session only (handlers/desktop_agent_sessions_routes.py).
    _sessions = "desktop_agent_sessions_routes"
    app.router.add_get(
        "/api/desktop-agent-sessions/overview",
        _deferred(_sessions, "api_desktop_agent_sessions_overview"),
    )
    app.router.add_get(
        "/api/desktop-agent-sessions/find", _deferred(_sessions, "api_desktop_agent_sessions_find")
    )
    app.router.add_post(
        "/api/desktop-agent-sessions/open", _deferred(_sessions, "api_desktop_agent_open_in_app")
    )
    # Its drawing tools' legs, behind the same check of the caller.
    _screen = "desktop_agent_screen_routes"
    app.router.add_post(
        "/api/desktop-agent-screen/draw", _deferred(_screen, "api_desktop_agent_screen_draw")
    )
    app.router.add_post(
        "/api/desktop-agent-screen/clear", _deferred(_screen, "api_desktop_agent_screen_clear")
    )
    app.router.add_post(
        "/api/desktop-agent-screen/clear-items",
        _deferred(_screen, "api_desktop_agent_screen_clear_items"),
    )
    # Asked by the tool servers before a call that names no session starts work
    # (``remote_turn.unidentified_refusal``): one boolean. Strict internal.
    app.router.add_get(
        "/api/crew-api/remote-credential-record",
        _deferred("crew_api_remote_record", "api_crew_api_remote_credential_record"),
    )
    # The Crew page's masked read of a conductor's work ledger (RFC Phase 4).
    # Deliberately NOT in ``_STRICT_INTERNAL_API_PATHS``: a browser is its only
    # caller, so it stays on cookie auth — the same split the agent-panel surface
    # draws between its MCP write and its browser read. Rows are masked of
    # ``worker_session_key``; see the module.
    #
    # Spelled "/api/crew-board" and NOT "/api/work-ledger/board" on purpose. That
    # list matches ``path == p or path.startswith(p + "/")`` and already holds
    # "/api/work-ledger" to cover "/record", "/brief" and "/report" — so a path
    # under that prefix would inherit MCP-only auth and 403 every browser call.
    # Keeping it off the prefix means the strict list needs no exception, which is
    # not a mechanism a security matcher should have to grow for a read route.
    app.router.add_get("/api/crew-board", _deferred("work_ledger_board", "api_work_ledger_board"))
    # The action half. Cookie-authed like the read above and for the same reason:
    # its principal is the dashboard owner, who already stops any session from the
    # Stop button. It resolves the worker session key from the store and never
    # returns it, which is what lets the page offer an affordance whose target the
    # masked read deliberately withholds.
    app.router.add_post(
        "/api/crew-board/action",
        _deferred("work_ledger_board", "api_work_ledger_board_action"),
    )
    # The conductor chat's worker guidance chip (``kiro_crew.worker_guidance``).
    # Cookie-authed and owner-only like the board, for the same reason.
    app.router.add_get(
        "/api/crew-board/guidance",
        _deferred("worker_guidance_chip", "api_worker_guidance_get"),
    )
    # The write half of the agent panel surface -- MCP-only, like the ledger
    # above. The READ, "/api/members/{slug}/panel", is registered here too and
    # stays on cookie auth because a browser is its only caller.
    #
    # Registered route-by-route through the deferred binder rather than by
    # calling the module's own `register_agent_panel_routes`: that call would
    # import the module at boot, which is what the boot-path rule forbids for an
    # optional subsystem. The paths are duplicated from that function, and
    # `test_agent_panel_routes_allocation` pins both spellings against each other.
    app.router.add_get(
        "/api/agent-panel/templates", _deferred("agent_panel", "api_agent_panel_templates")
    )
    app.router.add_post(
        "/api/agent-panel/publish", _deferred("agent_panel", "api_agent_panel_publish")
    )
    # The dynamic dashboard's agent surface. Under the same prefix, which is what
    # gives it the same auth: `_STRICT_INTERNAL_API_PATHS` lists `/api/agent-panel`
    # and the middleware matches by prefix, so these are MCP-only without a second
    # entry there.
    app.router.add_get(
        "/api/agent-panel/dashboard/fields", _deferred("agent_panel", "api_dashboard_fields")
    )
    app.router.add_post(
        "/api/agent-panel/dashboard/write", _deferred("agent_panel", "api_dashboard_write")
    )
    app.router.add_post(
        "/api/agent-panel/dashboard/save", _deferred("agent_panel", "api_dashboard_save")
    )
    app.router.add_get(
        "/api/agent-panel/dashboard/types", _deferred("agent_panel", "api_dashboard_types")
    )
    app.router.add_get(
        "/api/agent-panel/dashboard/templates", _deferred("agent_panel", "api_dashboard_templates")
    )
    app.router.add_post(
        "/api/agent-panel/dashboard/preview", _deferred("agent_panel", "api_dashboard_preview")
    )
    app.router.add_post(
        "/api/agent-panel/dashboard/apply", _deferred("agent_panel", "api_dashboard_apply")
    )
    app.router.add_post(
        "/api/agent-panel/dashboard/rollback", _deferred("agent_panel", "api_dashboard_rollback")
    )
    app.router.add_get(
        "/api/agent-panel/dashboard/snapshot", _deferred("agent_panel", "api_dashboard_snapshot")
    )
    app.router.add_post(
        "/api/agent-panel/dashboard/record", _deferred("agent_panel", "api_dashboard_record")
    )
    app.router.add_get(
        "/api/agent-panel/dashboard/read", _deferred("agent_panel", "api_dashboard_read")
    )
    app.router.add_get("/api/members/{slug}/panel", _deferred("agent_panel", "api_member_panel"))
    # The installed app's record door: an app token reaches it only through its
    # ``permissions.api`` grant, and the handler admits nothing else.
    app.router.add_post("/api/member-records/{slug}", _deferred("agent_panel", "api_member_record"))
    # A chat's background tasks (``handlers/background_tasks.py``): read at first request.
    app.router.add_get(
        "/api/chat/slots/{slot}/background-tasks",
        _deferred("background_tasks", "api_background_tasks"),
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/background-tasks/move",
        _deferred("background_tasks", "api_background_task_move"),
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/background-tasks/cancel-all",
        _deferred("background_tasks", "api_background_task_cancel_all"),
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/background-tasks/{task_id}/cancel",
        _deferred("background_tasks", "api_background_task_cancel"),
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/background-tasks/{task_id}/output",
        _deferred("background_tasks", "api_background_task_output"),
    )
    # A cron run's and a sub-agent's background jobs (``handlers/run_background_jobs.py``).
    app.router.add_get(
        "/api/crons/{job_id}/background-jobs",
        _deferred("run_background_jobs", "api_cron_background_jobs"),
    )
    app.router.add_post(
        "/api/crons/{job_id}/background-jobs/{task_id}/stop",
        _deferred("run_background_jobs", "api_cron_background_job_stop"),
    )
    app.router.add_get(
        "/api/spawn/{agent_id}/background-jobs",
        _deferred("run_background_jobs", "api_spawn_background_jobs"),
    )
    app.router.add_post(
        "/api/spawn/{agent_id}/background-jobs/{task_id}/stop",
        _deferred("run_background_jobs", "api_spawn_background_job_stop"),
    )
    # The crewmate's dynamic dashboard. Registered through the deferred binder for the
    # reason the panel's routes are: calling the module's own
    # `register_member_dashboard_routes` would import it at boot, which the boot-path
    # rule forbids for an optional subsystem. The path is duplicated from that
    # function, and `test_member_dashboard_routes` pins both spellings against each
    # other.
    app.router.add_get(
        "/api/members/{slug}/dashboard", _deferred("member_dashboard", "api_member_dashboard")
    )
    # The gap refetch: a page that cannot place a patch in order asks for the whole
    # read. A strict suffix of the ``/dashboard`` read path, separated by METHOD, so
    # the resolver needs no ordering between them.
    app.router.add_post(
        "/api/members/{slug}/dashboard/refetch",
        _deferred("member_dashboard", "api_member_dashboard_refetch"),
    )
    app.router.add_post(
        "/api/members/{slug}/dashboard/preview/apply",
        _deferred("member_dashboard", "api_member_dashboard_preview_apply"),
    )
    # The Refresh button: its state (GET) and the person's press (POST), which runs
    # the page's refresh scripts now with no model turn.
    app.router.add_get(
        "/api/members/{slug}/dashboard/refresh",
        _deferred("member_dashboard_refresh", "api_member_dashboard_refresh_read"),
    )
    app.router.add_post(
        "/api/members/{slug}/dashboard/refresh",
        _deferred("member_dashboard_refresh", "api_member_dashboard_refresh"),
    )
    app.router.add_post(
        "/api/members/{slug}/dashboard/summaries/on",
        _deferred("member_dashboard_refresh", "api_member_dashboard_summary_on"),
    )
    app.router.add_post(
        "/api/members/{slug}/dashboard/preview/discard",
        _deferred("member_dashboard", "api_member_dashboard_preview_discard"),
    )
    # UI guides (``kirocrew-guide``). The agent half is MCP-only and sits under
    # the strict "/api/guide/agent" prefix; the browser half is cookie-authed and
    # owner-only, deliberately OFF that prefix. Deferred like the panel: the server
    # is opt-in, so most gateways never load the module. The paths are duplicated
    # from ``guide.register_guide_routes``, and a test pins the two together.
    for _method, _path, _name in (
        ("GET", "/api/guide/agent/actions", "api_guide_agent_actions"),
        ("POST", "/api/guide/agent/start", "api_guide_agent_start"),
        ("GET", "/api/guide/agent/status", "api_guide_agent_status"),
        ("POST", "/api/guide/agent/cancel", "api_guide_agent_cancel"),
        ("POST", "/api/guide/agent/observe", "api_guide_agent_observe"),
        ("GET", "/api/guide/agent/language", "api_guide_agent_language"),
        ("GET", "/api/guide/pending", "api_guide_pending"),
        ("POST", "/api/guide/claim", "api_guide_claim"),
        ("POST", "/api/guide/progress", "api_guide_progress"),
        ("POST", "/api/guide/heartbeat", "api_guide_heartbeat"),
        ("POST", "/api/guide/cancel", "api_guide_cancel"),
        ("POST", "/api/guide/dismiss", "api_guide_dismiss"),
        ("POST", "/api/guide/replay", "api_guide_replay"),
        ("POST", "/api/guide/refuse", "api_guide_refuse"),
        ("POST", "/api/guide/replan", "api_guide_replan"),
        ("POST", "/api/guide/observe", "api_guide_observe"),
        ("POST", "/api/guide/open", "api_guide_open"),
    ):
        app.router.add_route(_method, _path, _deferred("guide", _name))
    # A guide link opened as an address (``guide_link.go_page``): the shell for
    # the person's own navigation, a plain redirect for any other load.
    app.router.add_get("/go/{kind}/{target}", _deferred("guide_link", "go_page"))
    # A crewmate's own record (``kirocrew-mate``). Same split again: the agent
    # half (update_self, the card-backed asks) is MCP-only under the strict
    # "/api/member/self" prefix; the undo is the user's click, owner-only cookie
    # auth, deliberately OFF that prefix under the member's own "/api/members/{slug}".
    for _method, _path, _name in (
        ("POST", "/api/member/self/update", "api_member_self_update"),
        ("POST", "/api/member/self/propose", "api_member_self_propose"),
        ("POST", "/api/members/{slug}/self-changes/{change_id}/undo", "api_member_self_undo"),
    ):
        app.router.add_route(_method, _path, _deferred("member_self", _name))
    # A bot's own facts, experiences and lessons (``memory_list``), MCP-only under the
    # same strict prefix; its deletes and edits are a card through ``propose``.
    app.router.add_post(
        "/api/member/self/memory/list",
        _deferred("member_memory_self", "api_member_self_memory_list"),
    )
    # The crewmate's capability catalog (``find_capabilities``), MCP-only under
    # the same strict prefix.
    app.router.add_post(
        "/api/member/self/capabilities",
        _deferred("member_capability_catalog", "api_member_self_capabilities"),
    )
    # A crewmate's goals (``member_goals``). The Goals tab's half is owner-only
    # cookie auth under the member's own "/api/members/{slug}"; the crewmate's
    # half (the kirocrew-mate goal tools) is MCP-only under the strict
    # "/api/member/self" prefix, like update_self.
    for _method, _path, _name in (
        ("GET", "/api/members/{slug}/goals", "api_member_goals_get"),
        (
            "DELETE",
            "/api/members/{slug}/goals/key-results/{kr_id}",
            "api_member_goals_key_result_delete",
        ),
        (
            "POST",
            "/api/members/{slug}/goals/key-results/{kr_id}/restore",
            "api_member_goals_key_result_restore",
        ),
        (
            "DELETE",
            "/api/members/{slug}/goals/items/{goal_id}",
            "api_member_goals_goal_delete",
        ),
        (
            "POST",
            "/api/members/{slug}/goals/items/{goal_id}/restore",
            "api_member_goals_goal_restore",
        ),
        ("POST", "/api/member/self/goals/read", "api_member_self_goals_read"),
        ("POST", "/api/member/self/goals/key-result", "api_member_self_key_result"),
        ("POST", "/api/member/self/goals/report", "api_member_self_goal_report"),
        ("POST", "/api/member/self/notes", "api_member_self_notes"),
    ):
        app.router.add_route(_method, _path, _deferred("member_goals", _name))
    # The Bot's Usage card, under the goals GET's own gate.
    app.router.add_get("/api/members/{slug}/usage", _deferred("member_usage", "api_member_usage"))
    # select_crew's routing decision: the tool runs in the sandbox, which cannot
    # reach a member's crew log, so the gateway writes it (``member_routing``).
    app.router.add_post(
        "/api/member-routing/decision",
        _deferred("member_routing", "api_member_routing_decision"),
    )
    # Spelled with ``add_put``: the ``crewmate.goal``, ``crewmate.key_results``
    # and ``crewmate.check_ins`` cards apply and undo through these routes, and
    # the card hook's route list is pinned against them.
    app.router.add_put(
        "/api/members/{slug}/goals/long-term",
        _deferred("member_goals", "api_member_goals_long_term"),
    )
    app.router.add_put(
        "/api/members/{slug}/goals/key-results",
        _deferred("member_goals", "api_member_goals_key_results"),
    )
    app.router.add_put(
        "/api/members/{slug}/goals/schedules",
        _deferred("member_goals", "api_member_goals_schedules"),
    )
    # A ``crewmate.import`` card's file step writes (and its Undo takes back) the
    # carried files; card steps only, owner only.
    app.router.add_post(
        "/api/members/{slug}/import-files",
        _deferred("crewmate_import_files", "api_member_import_files"),
    )
    app.router.add_delete(
        "/api/members/{slug}/import-files",
        _deferred("crewmate_import_files", "api_member_import_files_undo"),
    )
    # The ``crewmate.dashboard_page`` card's yes: it wakes the crewmate to write its page.
    app.router.add_post(
        "/api/members/{slug}/dashboard/page-offer",
        _deferred("member_page_offer", "api_member_page_offer"),
    )
    # A ``crewmate.import`` card's dashboard step adopts a shipped page on the new Bot,
    # and its Undo takes back that same version; card steps only, owner only.
    app.router.add_post(
        "/api/members/{slug}/dashboard/template",
        _deferred("member_import_dashboard", "api_member_import_dashboard"),
    )
    app.router.add_delete(
        "/api/members/{slug}/dashboard/template",
        _deferred("member_import_dashboard", "api_member_import_dashboard_undo"),
    )
    # Change cards. Same split as the guide: the agent half is MCP-only under the
    # strict "/api/cards/agent" prefix, the browser half is owner-only cookie auth.
    # The paths are duplicated from ``change_cards.register_change_card_routes``,
    # and a test pins the two together.
    for _method, _path, _name in (
        ("GET", "/api/cards/agent/kinds", "api_cards_agent_kinds"),
        ("GET", "/api/cards/agent/settings", "api_cards_agent_settings"),
        ("GET", "/api/cards/agent/capabilities", "api_cards_agent_capabilities"),
        ("GET", "/api/cards/agent/diagnose", "api_cards_agent_diagnose"),
        ("POST", "/api/cards/agent/propose", "api_cards_agent_propose"),
        ("GET", "/api/cards/agent/status", "api_cards_agent_status"),
        ("GET", "/api/cards/pending", "api_cards_pending"),
        ("POST", "/api/cards/{card_id}/preview", "api_cards_preview"),
        ("POST", "/api/cards/{card_id}/cancel", "api_cards_cancel"),
        ("POST", "/api/cards/{card_id}/dismiss", "api_cards_dismiss"),
        ("POST", "/api/members/import", "api_members_import"),
        ("GET", "/api/members/import/{sha256}/files", "api_members_import_files"),
    ):
        app.router.add_route(_method, _path, _deferred("change_cards", _name))
    from kiro_crew.dashboard import full_chat_waits

    app.on_startup.append(full_chat_waits.startup_warm)

    async def _stop_channel_card_redraws(app: web.Application) -> None:
        # A change card's redraws in Slack or Discord end with the gateway. Only a
        # gateway that showed a card in a channel loaded the module that keeps them.
        posts = sys.modules.get("kiro_crew.dashboard.change_card_channel_posts")
        if posts is not None:
            await posts.stop(app)

    app.on_shutdown.append(_stop_channel_card_redraws)
    # ``request_server`` (kirocrew-core): any template session asks for an MCP
    # server; MCP-only under the same strict "/api/cards/agent" prefix.
    for _method, _path, _name in (
        ("POST", "/api/cards/agent/request-server", "api_cards_agent_request_server"),
    ):
        app.router.add_route(_method, _path, _deferred("template_server_request", _name))
    # ``propose_hook`` (kirocrew-core): any chat or bot asks for a hook, same prefix.
    for _method, _path, _name in (
        ("POST", "/api/cards/agent/request-hook", "api_cards_agent_request_hook"),
    ):
        app.router.add_route(_method, _path, _deferred("request_hook", _name))
    # Its ``template.mcp_server`` card's step and Undo: owner-only cookie auth
    # (deliberately off the strict prefix), card-hooked.
    app.router.add_post(
        "/api/agents/detail/{name}/mcp-additions",
        _deferred("template_server_request", "api_template_mcp_addition_add"),
    )
    app.router.add_delete(
        "/api/agents/detail/{name}/mcp-additions/{server}",
        _deferred("template_server_request", "api_template_mcp_addition_remove"),
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/dashboard",
        _deferred("member_dashboard", "api_session_dashboard"),
    )
    # A Crew Mode root's workers for its side panel, under the same owner-only,
    # no-app gate as the root's dashboard read above.
    app.router.add_get(
        "/api/chat/slots/{slot}/crew-workers", _deferred("crew_workers", "api_crew_workers")
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/crew-workers/{worker}/steer",
        _deferred("crew_workers", "api_crew_worker_steer"),
    )
    # The conductor's approval card: a worker's pending tool approval, decided by the
    # dashboard owner through the per-slot approve route on the WORKER slot.
    app.router.add_post(
        "/api/chat/slots/{slot}/crew-workers/{worker}/approve",
        _deferred("crew_workers", "api_crew_worker_approve"),
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/crew-timeline", _deferred("crew_workers", "api_crew_timeline")
    )
    # One crew member's recap from the ledger and its crew log only (no model call),
    # for the crewmate Sessions tab's in-place expand. Same gate and tree check.
    app.router.add_get(
        "/api/chat/slots/{slot}/crew-workers/{worker}/recap",
        _deferred("crew_worker_recap", "api_crew_worker_recap"),
    )
    # Conductor mode "Pause all" / "Resume all": the Stop and Continue mechanisms over
    # the root's whole crew, under the same owner-only, no-app gate.
    app.router.add_post(
        "/api/chat/slots/{slot}/crew-workers/pause", _deferred("crew_pause", "api_crew_pause")
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/crew-workers/resume", _deferred("crew_pause", "api_crew_resume")
    )
    # What became of a Run in terminal: tells the owning crewmate thread, under the
    # same owner-only, no-app gate as the side-panel routes above.
    app.router.add_post(
        "/api/chat/slots/{slot}/terminal-run",
        _deferred("mate_terminal_run", "api_slot_terminal_run"),
    )
    app.router.add_get("/api/crons", handlers.api_crons)
    app.router.add_post("/api/crons", handlers.api_crons_create)
    app.router.add_delete("/api/crons", handlers.api_cron_batch_delete)
    app.router.add_get("/api/crons/history", handlers.api_cron_history_all)
    app.router.add_post("/api/crons/tools", handlers.api_cron_tools)
    app.router.add_get("/api/crons/{job_id}", handlers.api_cron_get)
    app.router.add_delete("/api/crons/{job_id}", handlers.api_cron_delete)
    app.router.add_patch("/api/crons/{job_id}", handlers.api_cron_update)
    # Operator-only vault-secret grants. The "/api/crons" prefix above makes
    # this reachable with X-Internal-Secret, so the HANDLER refuses proven
    # internal-secret callers (request["internal_auth"]) — machines request,
    # humans grant. See the handler docstring.
    app.router.add_put("/api/crons/{job_id}/secrets", handlers.api_cron_secret_grant)
    # Owner-only, refused to internal-secret callers and apps in the handler, as above.
    app.router.add_put("/api/crons/{job_id}/deny-rules", handlers.api_cron_deny_rules)
    app.router.add_post("/api/crons/{job_id}/enable", handlers.api_cron_enable)
    app.router.add_post("/api/crons/{job_id}/run", handlers.api_cron_run)
    app.router.add_post("/api/crons/{job_id}/cancel", handlers.api_cron_cancel)
    app.router.add_post("/api/crons/{job_id}/to-chat", handlers.api_cron_to_chat)
    app.router.add_post("/api/crons/{job_id}/ack", handlers.api_cron_ack)
    app.router.add_get("/api/crons/{job_id}/history", handlers.api_cron_history)
    app.router.add_get("/api/crons/{job_id}/history/{run_id}", handlers.api_cron_history_detail)
    app.router.add_get("/api/crons/{job_id}/script", handlers.api_cron_script_source)
    app.router.add_get("/api/cron-folders", handlers.api_cron_folders)
    app.router.add_post("/api/cron-folders", handlers.api_cron_folders_create)
    app.router.add_patch("/api/cron-folders/{folder_id}", handlers.api_cron_folders_update)
    app.router.add_delete("/api/cron-folders/{folder_id}", handlers.api_cron_folders_delete)
    app.router.add_get("/api/taskrunner", handlers.api_taskrunner_status)
    app.router.add_post("/api/taskrunner", handlers.api_taskrunner_start)
    app.router.add_post("/api/taskrunner/cancel", handlers.api_taskrunner_cancel)
    app.router.add_post("/api/send-message", handlers.api_send_message)
    app.router.add_post("/api/delete-message", handlers.api_delete_message)
    app.router.add_post("/api/update-message", handlers.api_update_message)
    # send_notification MCP tool (RFC notification bus Phase 5) — registered
    # here (not the dashboard-only block) so headless --slack-only mode
    # serves it too; it is on _STRICT_INTERNAL_API_PATHS like send-message.
    app.router.add_post("/api/notifications/agent", handlers.api_notification_agent_push)
    # dismiss_notification MCP tool; the strict-internal "/api/notifications/agent"
    # prefix covers it.
    app.router.add_post("/api/notifications/agent/dismiss", handlers.api_notification_agent_dismiss)
    # Session control. Registered here so the headless --slack-only server
    # serves the same MCP surface as the dashboard; every one is on
    # _STRICT_INTERNAL_API_PATHS, which test_session_control_routes_are_strict_internal
    # pins by deriving the route set from the router rather than a hand-copied list.
    app.router.add_post(
        "/api/session-control/create", _deferred("session_control", "api_session_control_create")
    )
    app.router.add_post(
        "/api/session-control/fork", _deferred("session_control", "api_session_control_fork")
    )
    app.router.add_post(
        "/api/session-control/stop", _deferred("session_control", "api_session_control_stop")
    )
    app.router.add_post(
        "/api/session-control/end-wait",
        _deferred("session_control", "api_session_control_end_wait"),
    )
    app.router.add_post(
        "/api/session-control/retry", _deferred("session_control", "api_session_control_retry")
    )
    app.router.add_post(
        "/api/session-control/continue",
        _deferred("session_control", "api_session_control_continue"),
    )
    app.router.add_post(
        "/api/session-control/set-model",
        _deferred("session_control", "api_session_control_set_model"),
    )
    app.router.add_post(
        "/api/session-control/set-color",
        _deferred("session_control", "api_session_control_set_color"),
    )
    app.router.add_post(
        "/api/session-control/set-note",
        _deferred("session_control", "api_session_control_set_note"),
    )
    app.router.add_post(
        "/api/session-control/reload",
        _deferred("session_control", "api_session_control_reload"),
    )
    app.router.add_post(
        "/api/session-control/rename",
        _deferred("session_control", "api_session_control_rename"),
    )
    app.router.add_post(
        "/api/session-control/generate-title",
        _deferred("session_control", "api_session_control_generate_title"),
    )
    app.router.add_post(
        "/api/session-control/close", _deferred("session_control", "api_session_control_close")
    )
    app.router.add_post(
        "/api/session-control/revive", _deferred("session_control", "api_session_control_revive")
    )
    app.router.add_get(
        "/api/session-control/history",
        _deferred("session_control", "api_session_control_history"),
    )
    app.router.add_post(
        "/api/session-control/send", _deferred("session_control", "api_session_control_send")
    )
    app.router.add_post(
        "/api/session-control/broadcast",
        _deferred("session_control", "api_session_control_broadcast"),
    )
    app.router.add_get(
        "/api/session-control/status",
        _deferred("session_control", "api_session_control_status"),
    )
    app.router.add_post(
        "/api/session-control/adopt", _deferred("session_control", "api_session_control_adopt")
    )
    app.router.add_post(
        "/api/session-control/handoff",
        _deferred("session_control", "api_session_control_handoff"),
    )
    app.router.add_post(
        "/api/session-control/release",
        _deferred("session_control", "api_session_control_release"),
    )
    app.router.add_get(
        "/api/session-control/read", _deferred("session_control", "api_session_control_read")
    )
    app.router.add_get(
        "/api/session-control/summary",
        _deferred("session_control", "api_session_control_summary"),
    )
    # Crew-scoped session reads (the crew= scope on the session read MCP tools).
    # Registered HERE, not in the dashboard-only connections block, so both
    # gateway entrypoints route them: a headless --slack-only gateway builds no
    # tunnel manager, and there the handlers answer MANAGER_UNAVAILABLE_CODE
    # rather than a route miss the tool would read as "no such endpoint". All
    # three are on _STRICT_INTERNAL_API_PATHS (internal-secret, no browser
    # caller), exactly like /api/sessions/summarize.
    app.router.add_get("/api/crew-sessions/search", _deferred_instances("api_crew_sessions_search"))
    app.router.add_get("/api/crew-sessions/list", _deferred_instances("api_crew_sessions_list"))
    app.router.add_get("/api/crew-sessions/read", _deferred_instances("api_crew_sessions_read"))
    app.router.add_post(
        "/api/session-control/queue", _deferred("session_control", "api_session_control_queue")
    )
    # crew_list: the remote-dispatch crew roster (handlers/remote_crew_list.py).
    app.router.add_get(
        "/api/session-control/crews",
        _deferred("remote_crew_list", "api_session_control_crews"),
    )
    # worker_capabilities: the before-dispatch worker lookup
    # (handlers/worker_capabilities.py).
    app.router.add_get(
        "/api/session-control/worker-capabilities",
        _deferred("worker_capabilities", "api_session_control_worker_capabilities"),
    )
    app.router.add_post(
        "/api/session-control/run-queued",
        _deferred("session_control", "api_session_control_run_queued"),
    )
    # Settings -> Browser on Browser Harness (handlers/browser_harness_status.py):
    # the engine's install state and connection, the install job, a bounded
    # connect test and a disconnect. Owner cookie/token only; every one of them
    # refuses an internal-secret caller, so an agent cannot install an interpreter
    # the gateway executes or connect to the owner's Chrome by itself. The old
    # ``/api/browser/install`` pair (Playwright CLI) is replaced here outright.
    app.router.add_get("/api/browser/status", handlers.api_browser_harness_status)
    app.router.add_post("/api/browser/install", handlers.api_browser_harness_install)
    app.router.add_post("/api/browser/test", handlers.api_browser_harness_test)
    app.router.add_post("/api/browser/disconnect", handlers.api_browser_harness_disconnect)
    # Computer use: the thin ``kirocrew-computer`` stdio shim's only call. Lives
    # HERE (rather than in the dashboard-only block, where the browser-called
    # config pair sits) so the headless ``--slack-only`` server exposes it too —
    # kiro-cli spawns the shim on both entrypoints. It is in
    # ``_STRICT_INTERNAL_API_PATHS``: loopback + ``X-Internal-Secret`` only, no
    # cookie fall-through, because no browser ever calls it.
    app.router.add_post("/api/computer-use/invoke", handlers.api_computer_use_invoke)
    # The ``browser`` MCP tool's forwarding leg onto the Browser Harness. Same
    # trust class as ``invoke``: loopback + ``X-Internal-Secret`` only, listed in
    # ``_STRICT_INTERNAL_API_PATHS``, no browser caller, headless server too.
    app.router.add_post("/api/browser/op", handlers.api_browser_op)
    # The forwarding leg of a tool an installed app declares (manifest
    # ``agentTools``): the ``kirocrew-core`` server posts the call, the handler hands it
    # to the declaring app's own route. Same trust class as ``/api/browser/op``.
    app.router.add_post(
        "/api/app-tools/call", _deferred("app_agent_tools", "api_app_agent_tool_call")
    )
    # An app tool's request for an owner action (``ctx.owner_actions.ask``): the
    # ``kirocrew-core`` server posts it with the calling chat's verified key, and the
    # gateway asks the owner in that chat. Same trust class as the call.
    app.router.add_post(
        "/api/owner-actions/agent/request",
        _deferred("owner_actions", "api_owner_action_request"),
    )
    # The approved third-party tools that server lists: the approvals are in a store
    # the session sandbox masks. Same trust class as the call.
    app.router.add_get(
        "/api/app-tools/list", _deferred("app_agent_tools", "api_app_agent_tool_list")
    )
    # The parked ``browser`` tool's hand-back poll while the person holds the browser.
    app.router.add_post("/api/browser/handback", handlers.api_browser_handback)
    # The parked ``ask`` op's poll: an outcome word, never what the person typed.
    app.router.add_post("/api/browser/ask/poll", handlers.api_browser_ask_poll)
    # The live-view frame ingress. Registered alongside ``invoke`` (not in
    # the dashboard-only block) because the capture that produces a frame runs on
    # BOTH entrypoints — a ``--slack-only`` gateway drives the desktop too, and its
    # dashboard-less state simply has no owner sockets to deliver to.
    app.router.add_post("/api/computer-use/frame", handlers.api_computer_use_frame)
    app.router.add_post("/api/session-keepalive", handlers.api_session_keepalive)
    # Chinese dictionary words for an mcp-core session search: the gateway holds
    # the host's one copy of the dictionary. In _STRICT_INTERNAL_API_PATHS, and the
    # handler re-checks loopback and the secret itself. Deferred so the boot path
    # never imports the segmenter.
    app.router.add_post("/api/search/segment", _deferred("search_segment", "api_search_segment"))
    app.router.add_post("/api/session-directive", handlers.api_session_directive)
    app.router.add_get("/api/session-tool-policy", handlers.api_session_tool_policy)
    app.router.add_post("/api/slack-profile", handlers.api_slack_profile)
    app.router.add_post("/api/slack-history", handlers.api_slack_history)
    # Slack code channels: the gateway leg of the code_channel_* MCP tools. STRICT
    # (``_STRICT_INTERNAL_API_PATHS``); the handler refuses unless the transport
    # attests the caller's session, and acts only on that session's own channel.
    app.router.add_post(
        "/api/slack/code-channel/tool",
        _deferred("slack_code_channel_tools", "api_code_channel_tool"),
    )
    app.router.add_get("/api/notifications", handlers.api_notifications)
    app.router.add_post("/api/notifications/push", handlers.api_push_notification)
    # An app's own notes, for its backend (both entrypoints) and its page; the
    # handlers scope every read and ack to the caller app's host-stamped source.
    app.router.add_get("/api/notifications/own", handlers.api_own_notifications)
    app.router.add_post("/api/notifications/own/ack", handlers.api_own_notification_ack)
    app.router.add_post("/api/notifications/clear", handlers.api_notifications_clear)

    # Auto-nudge (feature-flagged — returns 503 when KIROCREW_AUTONUDGE unset)
    from kiro_crew.dashboard.handlers.autonudge import (
        api_autonudge_delete,
        api_autonudge_fire,
        api_autonudge_get,
        api_autonudge_list,
        api_autonudge_start,
        api_autonudge_update,
        api_monitor_clear,
        api_monitor_contract,
        api_monitor_create,
        api_monitor_restart,
        api_monitor_slot_get,
        api_monitor_stop,
        api_monitor_update,
        api_monitors_list,
        api_session_monitor_get,
    )

    app.router.add_get("/api/autonudge", api_autonudge_list)
    app.router.add_get("/api/autonudge/session-monitor", api_session_monitor_get)
    app.router.add_post("/api/autonudge", api_autonudge_start)
    app.router.add_get("/api/autonudge/slot/{slot_key}", api_autonudge_get)
    app.router.add_patch("/api/autonudge/{loop_id}", api_autonudge_update)
    app.router.add_delete("/api/autonudge/{loop_id}", api_autonudge_delete)
    app.router.add_post("/api/autonudge/{loop_id}/fire", api_autonudge_fire)
    app.router.add_get("/api/monitors", api_monitors_list)
    app.router.add_post("/api/monitors", api_monitor_create)
    app.router.add_get("/api/monitors/slot/{slot_key}", api_monitor_slot_get)
    app.router.add_patch("/api/monitors/{monitor_id}", api_monitor_update)
    app.router.add_post("/api/monitors/{monitor_id}/stop", api_monitor_stop)
    app.router.add_post("/api/monitors/{monitor_id}/clear", api_monitor_clear)
    app.router.add_post("/api/monitors/{monitor_id}/restart", api_monitor_restart)
    # The runtime monitor data contract: a cookie-authed READ served
    # beside the autonudge/monitor reads above. Deliberately NOT on
    # _STRICT_INTERNAL_API_PATHS -- a browser is its only caller, so it stays on
    # the same cookie auth as GET /api/autonudge.
    app.router.add_get("/api/monitor-contract", api_monitor_contract)
    # A chat's schedules, for the nudge popover's list: the owner gate of the routes above.
    from kiro_crew.dashboard.handlers.chat_schedules import (
        api_chat_schedule_delete,
        api_chat_schedule_run,
        api_chat_schedule_update,
        api_chat_schedules_get,
    )

    app.router.add_get("/api/chat-schedules/slot/{slot_key}", api_chat_schedules_get)
    app.router.add_patch("/api/chat-schedules/slot/{slot_key}/{job_id}", api_chat_schedule_update)
    app.router.add_delete("/api/chat-schedules/slot/{slot_key}/{job_id}", api_chat_schedule_delete)
    app.router.add_post("/api/chat-schedules/slot/{slot_key}/{job_id}/run", api_chat_schedule_run)

    # Agent questions. The MCP ask_question tool opens a BLOCKING card through
    # /api/agent-ask/* (strict internal paths, the caller's attested session
    # only); with no attested identity or no attached dashboard it shows no card
    # (see mcp_tools.control.ask_question). The UI reads /pending to rehydrate cards
    # after a reload and answers or dismisses them through the routes below, and
    # POST /api/ask-question still opens a blocking wait for any caller that
    # uses it — so none of these may be wrapped in short-timeout middleware.
    from kiro_crew.dashboard.handlers.ask_question import (
        api_agent_ask_open,
        api_agent_ask_wait,
        api_agent_ask_withdraw,
        api_ask_question,
        api_ask_question_answer,
        api_ask_question_dismiss,
        api_ask_question_pending,
    )

    app.router.add_post("/api/ask-question", api_ask_question)
    # Registered before the {ask_id} route so the literal path is not captured
    # as an ask_id.
    app.router.add_get("/api/ask-question/pending", api_ask_question_pending)
    app.router.add_post("/api/ask-question/dismiss", api_ask_question_dismiss)
    app.router.add_post("/api/ask-question/{ask_id}/answer", api_ask_question_answer)
    app.router.add_post("/api/agent-ask/open", api_agent_ask_open)
    # Literal, so registered before {ask_id}: one long-poll over many parked cards.
    # The runtime fabric's route: main has none, so off it is not registered.
    if fabric:
        app.router.add_post(
            "/api/agent-ask/watch", _deferred("agent_ask_watch", "api_agent_ask_watch")
        )
        # A wait there may also peek (``{"peek": true}``) at a card the watch said ended.
        app.router.add_post(
            "/api/agent-ask/{ask_id}/wait", _deferred("agent_ask_watch", "api_agent_ask_wait")
        )
    else:
        app.router.add_post("/api/agent-ask/{ask_id}/wait", api_agent_ask_wait)
    app.router.add_post("/api/agent-ask/{ask_id}/withdraw", api_agent_ask_withdraw)

    # Decision cards: a Bot opens and withdraws its own through /api/agent-decision/*
    # (strict internal paths, the caller's attested Bot thread only); the owner's
    # dashboard reads them, and answers through POST /api/chat.
    # Deferred: an optional, preview-gated subsystem is not imported at boot.
    app.router.add_get(
        "/api/decision-cards", _deferred("decision_cards", "api_decision_cards_list")
    )
    app.router.add_get(
        "/api/decision-cards/{card_id}/frame",
        _deferred("decision_cards", "api_decision_card_frame"),
    )
    app.router.add_get(
        "/api/decision-cards/{card_id}/picture/{name}",
        _deferred("decision_cards", "api_decision_card_picture"),
    )
    app.router.add_post(
        "/api/agent-decision/open", _deferred("decision_cards", "api_agent_decision_open")
    )
    app.router.add_post(
        "/api/agent-decision/{card_id}/withdraw",
        _deferred("decision_cards", "api_agent_decision_withdraw"),
    )
    app.router.add_post(
        "/api/agent-decision/list", _deferred("decision_cards", "api_agent_decision_list")
    )
    app.router.add_post(
        "/api/agent-decision/command-picture",
        _deferred("command_pictures", "api_agent_command_picture"),
    )
    app.router.add_get(
        "/api/command-cards/{slot}/face", _deferred("command_pictures", "api_command_card_face")
    )

    # Artifacts — persistent, versioned LLM-generated UI
    app.router.add_get("/api/artifacts", api_artifacts_list)

    # Dynamic Workflows (M6) — author, run, monitor, cancel, rerun
    from kiro_crew.dashboard.handlers.workflows import (
        api_workflow_author,
        api_workflow_definition_apps,
        api_workflow_definition_get,
        api_workflow_definition_remove,
        api_workflow_definition_run,
        api_workflow_definition_update,
        api_workflow_definitions,
        api_workflow_definitions_create,
        api_workflow_engine,
        api_workflow_run,
        api_workflow_run_cancel,
        api_workflow_run_get,
        api_workflow_run_intent,
        api_workflow_run_promote,
        api_workflow_run_rerun,
        api_workflow_run_update_definition,
        api_workflow_run_update_preview,
        api_workflow_runs,
        api_workflow_step_transcript,
    )

    app.router.add_post("/api/workflows/author", api_workflow_author)
    app.router.add_post("/api/workflows/run", api_workflow_run)
    app.router.add_post("/api/workflows/run_intent", api_workflow_run_intent)
    app.router.add_get("/api/workflows/definitions", api_workflow_definitions)
    app.router.add_post("/api/workflows/definitions", api_workflow_definitions_create)
    app.router.add_post(
        "/api/workflows/definitions/{workflow_ref}/run", api_workflow_definition_run
    )
    app.router.add_get("/api/workflows/definitions/{workflow_ref}", api_workflow_definition_get)
    app.router.add_patch(
        "/api/workflows/definitions/{workflow_ref}", api_workflow_definition_update
    )
    app.router.add_delete(
        "/api/workflows/definitions/{workflow_ref}", api_workflow_definition_remove
    )
    app.router.add_put(
        "/api/workflows/definitions/{workflow_ref}/apps", api_workflow_definition_apps
    )
    app.router.add_get("/api/workflows/engine", api_workflow_engine)
    app.router.add_get("/api/workflows/runs", api_workflow_runs)
    app.router.add_get("/api/workflows/runs/{run_id}", api_workflow_run_get)
    app.router.add_get(
        "/api/workflows/runs/{run_id}/agents/{agent_id}/transcript", api_workflow_step_transcript
    )
    app.router.add_post("/api/workflows/runs/{run_id}/promote", api_workflow_run_promote)
    app.router.add_get(
        "/api/workflows/runs/{run_id}/update-definition", api_workflow_run_update_preview
    )
    app.router.add_post(
        "/api/workflows/runs/{run_id}/update-definition", api_workflow_run_update_definition
    )
    app.router.add_post("/api/workflows/runs/{run_id}/cancel", api_workflow_run_cancel)
    app.router.add_post("/api/workflows/runs/{run_id}/rerun", api_workflow_run_rerun)

    # KAS's own workflow engine, served only while Kiro Agent is the backend and
    # ``agent.kas_workflows`` is on. Deferred, so registering the routes imports no
    # handler: a gateway start loads the module on a worker thread after the bind
    # (``workflow_startup._install_kas_workflow_hooks``), else the first request does.
    #
    # ``/recipes/detail`` is a distinct path from ``/recipes``; register the
    # static detail GET before the bare recipes GET for clarity. Create (POST)
    # and delete (DELETE) share the ``/recipes`` path by method.
    app.router.add_get(
        "/api/workflows/kas/recipes/detail", _deferred("kas_workflows", "api_kas_recipe_detail")
    )
    app.router.add_get("/api/workflows/kas/recipes", _deferred("kas_workflows", "api_kas_recipes"))
    app.router.add_post(
        "/api/workflows/kas/recipes", _deferred("kas_workflows", "api_kas_recipe_create")
    )
    app.router.add_delete(
        "/api/workflows/kas/recipes", _deferred("kas_workflows", "api_kas_recipe_delete")
    )
    app.router.add_get("/api/workflows/kas/state", _deferred("kas_workflows", "api_kas_state"))
    app.router.add_get("/api/workflows/kas/runs", _deferred("kas_workflows", "api_kas_runs"))
    app.router.add_post("/api/workflows/kas/runs", _deferred("kas_workflows", "api_kas_run_start"))
    app.router.add_get(
        "/api/workflows/kas/runs/{workflow_id}", _deferred("kas_workflows", "api_kas_run_get")
    )
    app.router.add_get(
        "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/transcript",
        _deferred("kas_workflows", "api_kas_step_transcript"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/reply",
        _deferred("kas_workflows", "api_kas_step_reply"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/model",
        _deferred("kas_workflows", "api_kas_step_model"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/grant",
        _deferred("kas_workflows", "api_kas_step_grant"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/complete",
        _deferred("kas_workflows", "api_kas_step_complete"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/cancel",
        _deferred("kas_workflows", "api_kas_step_cancel"),
    )
    # Before the {action} catch-all, which would otherwise take these names.
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/retry",
        _deferred("kas_workflows", "api_kas_run_retry"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/restart",
        _deferred("kas_workflows", "api_kas_run_restart"),
    )
    app.router.add_post(
        "/api/workflows/kas/runs/{workflow_id}/{action}",
        _deferred("kas_workflows", "api_kas_run_control"),
    )
    app.router.add_post(
        "/api/workflows/kas/approvals/{key}", _deferred("kas_workflows", "api_kas_approval_answer")
    )
    app.router.add_post(
        "/api/workflows/kas/questions/{key}", _deferred("kas_workflows", "api_kas_question_answer")
    )
    app.router.add_post(
        "/api/workflows/kas/slots/{slot}/reconnect",
        _deferred("kas_workflows", "api_kas_slot_reconnect"),
    )
    app.router.add_get(
        "/api/workflows/kas/slots/{slot}/runs", _deferred("kas_workflows", "api_kas_slot_runs")
    )

    # Artifacts — persistent, versioned LLM-generated UI
    app.router.add_get("/api/artifacts", api_artifacts_list)
    app.router.add_post("/api/artifacts", api_artifacts_create)
    # Static sub-paths MUST precede the ``/{slug}`` dynamic route below, else
    # "session-docs" / "materialize" / "publish-providers" would be captured as
    # a slug (aiohttp matches routes in registration order).
    from kiro_crew.dashboard.handlers.webapp_preview import register_webapp_preview_routes

    register_webapp_preview_routes(app)
    # The document channel artifact and widget frames load from — see
    # handlers/sandbox_doc.py for why a blob: URL was not survivable.
    from kiro_crew.dashboard.handlers.sandbox_doc import register_sandbox_doc_routes

    register_sandbox_doc_routes(app)
    # An http(s) download URL for browsers that drop a blob: download.
    from kiro_crew.dashboard.handlers.artifact_download import register_artifact_download_routes

    register_artifact_download_routes(app)
    app.router.add_get("/api/artifacts/session-docs", api_artifact_session_docs)
    app.router.add_post("/api/artifacts/materialize", api_artifact_materialize)
    app.router.add_get("/api/artifacts/publish-providers", api_artifact_publish_providers)
    app.router.add_get("/api/artifacts/{slug}", api_artifact_detail)
    app.router.add_get("/api/artifacts/{slug}/asset", api_artifact_asset)
    app.router.add_get("/api/artifacts/{slug}/docx", api_artifact_docx)
    from kiro_crew.dashboard.handlers.artifacts import (
        api_canvas_asset_read,
        api_canvas_asset_upload,
    )

    app.router.add_post("/api/artifacts/{slug}/assets", api_canvas_asset_upload)
    app.router.add_get("/api/artifacts/{slug}/assets/{name}", api_canvas_asset_read)
    app.router.add_patch("/api/artifacts/{slug}", api_artifact_update)
    app.router.add_delete("/api/artifacts/{slug}", api_artifact_delete)
    app.router.add_post("/api/artifacts/{slug}/settle", api_artifact_settle_blank)
    app.router.add_get("/api/artifacts/{slug}/versions", api_artifact_versions)
    app.router.add_get("/api/artifacts/{slug}/versions/{version}", api_artifact_version_detail)
    app.router.add_get("/api/artifacts/{slug}/events", api_artifact_events)
    app.router.add_post("/api/artifacts/{slug}/events", api_artifact_record_event)
    # Publishing / sharing
    app.router.add_post("/api/artifacts/{slug}/publish", api_artifact_publish)
    app.router.add_delete("/api/artifacts/{slug}/publish", api_artifact_unpublish)
    app.router.add_post("/api/artifacts/{slug}/publish/refresh", api_artifact_refresh_sharing)
    app.router.add_post("/api/artifacts/{slug}/publish/reprobe-notice", api_artifact_reprobe_notice)
    app.router.add_patch("/api/artifacts/{slug}/sharing", api_artifact_update_sharing)
    app.router.add_patch("/api/artifacts/{slug}/relocate", api_artifact_relocate)
    # Upstream sync (fork/publication lineage) — pull / status / overwrite
    app.router.add_post("/api/artifacts/{slug}/pull-latest", api_artifact_pull_latest)
    app.router.add_get("/api/artifacts/{slug}/upstream-status", api_artifact_upstream_status)
    app.router.add_post("/api/artifacts/{slug}/overwrite-remote", api_artifact_overwrite_remote)
    # Remote artifacts — provider-routed browse / clone / fork. Inert in the
    # public edition (empty provider registry -> 404); a companion registers
    # providers via the CPP publish seam.
    app.router.add_get("/api/remote-artifacts/{provider}/browse", api_remote_artifacts_browse)
    # external_id travels in the JSON body, NOT a path segment: provider-native
    # ids can contain "/" (e.g. nested provider repo paths), which a single
    # {external_id} segment cannot carry — the router decodes a percent-encoded
    # slash before matching and 404s. Body transport is slash-safe.
    app.router.add_post("/api/remote-artifacts/{provider}/clone", api_remote_artifacts_clone)
    app.router.add_post("/api/remote-artifacts/{provider}/fork", api_remote_artifacts_fork)
    # Single remote artifact fetch (content source for the remote-detail view).
    # external_id is a path segment here — browser-only, and the ids that reach
    # this route come from the browse listing (no embedded slash). The more
    # specific {external_id}/comments* routes below still match first.
    app.router.add_get("/api/remote-artifacts/{provider}/{external_id}", api_remote_artifact_get)
    # Per-remote-artifact comments (remote-detail view of a provider-hosted
    # artifact the user has no local copy of). external_id here IS a path segment
    # — these are browser-only, comment ops target a single already-resolved
    # artifact, and the provider ids that reach this route are the browse/detail
    # listing's own ids (no embedded slash). Empty registry -> get_provider raises
    # -> the handlers return a clear error, never a 500.
    app.router.add_get(
        "/api/remote-artifacts/{provider}/{external_id}/comments",
        api_remote_artifact_comments,
    )
    app.router.add_post(
        "/api/remote-artifacts/{provider}/{external_id}/comments",
        api_remote_artifact_post_comment,
    )
    app.router.add_post(
        "/api/remote-artifacts/{provider}/{external_id}/comments/{comment_id}/reply",
        api_remote_artifact_reply_comment,
    )
    app.router.add_post(
        "/api/remote-artifacts/{provider}/{external_id}/comments/{comment_id}/review",
        api_remote_artifact_mark_review,
    )
    app.router.add_delete(
        "/api/remote-artifacts/{provider}/{external_id}/comments/{comment_id}",
        api_remote_artifact_delete_comment,
    )

    # Artifact folders. ``/api/artifact-folders`` (hyphen) never
    # collides with the ``/api/artifacts/{slug}`` dynamic route.
    app.router.add_get("/api/artifact-folders", api_artifact_folders)
    app.router.add_post("/api/artifact-folders", api_artifact_folder_create)
    app.router.add_patch("/api/artifact-folders/{id}", api_artifact_folder_update)
    app.router.add_delete("/api/artifact-folders/{id}", api_artifact_folder_delete)
    app.router.add_patch("/api/artifacts/{slug}/folder", api_artifact_set_folder)
    app.router.add_patch("/api/artifacts/{slug}/pin", api_artifact_set_pinned)
    # Artifact comments (durable local store)
    app.router.add_get("/api/artifacts/{slug}/comments", api_artifact_comments)
    app.router.add_post("/api/artifacts/{slug}/comments", api_artifact_post_comment)
    app.router.add_patch("/api/artifacts/{slug}/comments/{comment_id}", api_artifact_edit_comment)
    app.router.add_post(
        "/api/artifacts/{slug}/comments/{comment_id}/reply", api_artifact_reply_comment
    )
    app.router.add_post(
        "/api/artifacts/{slug}/comments/{comment_id}/review", api_artifact_mark_review
    )
    app.router.add_post(
        "/api/artifacts/{slug}/comments/{comment_id}/resolve", api_artifact_resolve_comment
    )
    app.router.add_post(
        "/api/artifacts/{slug}/comments/{comment_id}/reopen", api_artifact_reopen_comment
    )
    app.router.add_delete(
        "/api/artifacts/{slug}/comments/{comment_id}", api_artifact_delete_comment
    )
