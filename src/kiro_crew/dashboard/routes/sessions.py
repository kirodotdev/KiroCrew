"""Route registration for session workspace, folders, message pins, tags.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import chat, chat_voice, handlers, mode_scope, openai_compat
from kiro_crew.dashboard.handlers import chat_elicitation
from kiro_crew.dashboard.handlers import debug as debug_handlers
from kiro_crew.dashboard.handlers import session_environments as session_environment_handlers
from kiro_crew.dashboard.handlers import slot_question, title_prompt, yolo_ack, yolo_off


def register(app: web.Application) -> None:
    """Register the sessions routes on *app*."""
    # Session workspace (Orchestrated Chat)
    app.router.add_get("/api/sessions/{id}/agents", handlers.api_session_agents_list)
    app.router.add_get("/api/sessions/{id}/agents/{agent_id}", handlers.api_session_agent_result)
    app.router.add_get(
        "/api/sessions/{id}/agents/{agent_id}/stream", handlers.api_session_agent_stream
    )
    # Crew log: the projection paths are registered first, ahead of the range read
    # they share a prefix with, per this module's ordering rule. The batch read is
    # ahead of the per-name one so its literal path is matched before the pattern
    # that would otherwise capture "projections" as a name.
    app.router.add_get(
        "/api/sessions/{id}/crew-log/projections",
        handlers.api_session_crew_log_projections,
    )
    app.router.add_get(
        "/api/sessions/{id}/crew-log/projection/{name}",
        handlers.api_session_crew_log_projection,
    )
    app.router.add_get("/api/sessions/{id}/crew-log", handlers.api_session_crew_log)
    # The unit-keyed door the ``kirocrew-crew-log`` MCP server proxies. A separate
    # prefix from the two routes above because its authorization model is
    # different (an internal caller scoped on the session key it forwards, rather
    # than the owner's cookie), not because the data differs -- both doors call the
    # same page reader and the same fold. Literal paths before the patterned ones,
    # per this module's ordering rule.
    app.router.add_get("/api/crew-log/sessions", handlers.api_crew_log_sessions)
    app.router.add_get("/api/crew-log/resolve", handlers.api_crew_log_resolve)
    app.router.add_get(
        "/api/crew-log/units/{unit}/projection/{name}", handlers.api_crew_log_unit_projection
    )
    app.router.add_get("/api/crew-log/units/{unit}/page", handlers.api_crew_log_unit_page)
    # The five debug reads the ``kirocrew-debug`` MCP server proxies. Same door
    # class as the crew-log block above -- an internal caller scoped on the session
    # key it forwards, never a browser cookie -- which is why they register beside
    # it rather than among the system routes. All five are literal paths under one
    # prefix, which is also the single entry ``server._STRICT_INTERNAL_API_PATHS``
    # needs, so a sixth route cannot land outside the strict transport by omission.
    # Authorization is in each handler, and it is STRICTER than the crew log's: the
    # four host-wide views (gateway, threads, processes, snapshots) are the owner's
    # own dashboard tab alone, because a dispatch tree bounds whose conversation you
    # may read and does not bound a view of the host.
    app.router.add_get("/api/debug/gateway", debug_handlers.api_debug_gateway)
    app.router.add_get("/api/debug/refusals", debug_handlers.api_debug_refusals)
    app.router.add_get("/api/debug/threads", debug_handlers.api_debug_threads)
    app.router.add_get("/api/debug/processes", debug_handlers.api_debug_processes)
    app.router.add_get("/api/debug/snapshots", debug_handlers.api_debug_snapshots)
    app.router.add_get("/api/capability/mcp/registry", handlers.api_capability_mcp_registry)
    app.router.add_post("/api/chat/slots/{slot}/resume", chat.api_chat_slot_resume)
    app.router.add_post("/api/chat/slots/{slot}/approve", chat.api_chat_slot_approve)
    # The slot's own ask_question card, for its owner app (ChatEmbed) or the owner.
    app.router.add_get("/api/chat/slots/{slot}/question", slot_question.api_chat_slot_question)
    app.router.add_post(
        "/api/chat/slots/{slot}/question/answer", slot_question.api_chat_slot_question_answer
    )
    # The native mid-turn card's two routes: steer its answer into the running
    # turn (app provenance), and retire its needs_input status.
    app.router.add_post(
        "/api/chat/slots/{slot}/question/steer", slot_question.api_chat_slot_question_steer
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/question/dismiss", slot_question.api_chat_slot_question_dismiss
    )
    app.router.add_post(
        "/api/chat/slots/{slot}/elicitation", chat_elicitation.api_chat_slot_elicitation
    )
    app.router.add_post("/api/chat/mode", chat.api_chat_mode)
    # The owner's acknowledgement of the YOLO confirmation, kept on the gateway so a
    # fresh browser profile still skips it. Machine owner only, on both verbs.
    app.router.add_get("/api/chat/yolo-ack", yolo_ack.api_yolo_ack_get)
    app.router.add_put("/api/chat/yolo-ack", yolo_ack.api_yolo_ack_put)
    # Settings > Security's Turn off: ends YOLO for every session, leaves each chat's mode.
    app.router.add_post("/api/chat/yolo-off", yolo_off.api_chat_yolo_off)
    # The picker's All chats pill, Settings > Security's YOLO scope, and the one-time
    # banner of an old YOLO moved to Trust on all chats. Machine owner only.
    app.router.add_post("/api/chat/all-chats-mode", mode_scope.api_all_chats_mode)
    app.router.add_post("/api/chat/yolo-scope", mode_scope.api_yolo_scope)
    app.router.add_post(
        "/api/chat/yolo-migration-notice/dismiss", mode_scope.api_yolo_migration_notice_dismiss
    )
    app.router.add_post("/api/chat/nav/resolve-links", chat.api_chat_nav_resolve_links)
    # The built-in title prompt the Title instructions setting edits; machine owner only.
    app.router.add_get("/api/chat/title-prompt", title_prompt.api_chat_title_prompt)
    app.router.add_post("/api/chat/slots/{slot}/generate-title", chat.api_chat_slot_generate_title)
    app.router.add_patch("/api/chat/slots/{slot}/title", chat.api_chat_slot_rename)
    app.router.add_post("/api/chat/slots/{slot}/regenerate", chat.api_chat_slot_regenerate)
    app.router.add_post("/api/chat/slots/{slot}/switch-variant", chat.api_chat_slot_switch_variant)
    # An edit-resend is the owner writing, so it retires the slot's waiting-on-you asks.
    from kiro_crew.dashboard.waiting_on_you_events import retiring_on_success

    app.router.add_post(
        "/api/chat/slots/{slot}/edit-resend", retiring_on_success(chat.api_chat_slot_edit_resend)
    )
    app.router.add_post("/api/chat/slots/{slot}/rewind", chat.api_chat_slot_rewind)
    # Folders
    app.router.add_get("/api/chat/folders", chat.api_chat_folders)
    app.router.add_post("/api/chat/folders", chat.api_chat_folder_create)
    # Deliberately OUTSIDE /api/chat: app API grants are prefix-matched, so a
    # pre-existing app permission for /api/chat/folders (folder CRUD) must not
    # silently inherit host-filesystem enumeration. An app that calls these
    # declares /api/project-scaffold, and an approved entry inside that
    # namespace is also what turns them on (chat_folder_scaffold).
    app.router.add_post("/api/project-scaffold/scan", chat.api_chat_folders_scan)
    app.router.add_post("/api/project-scaffold/create", chat.api_chat_folders_scaffold)
    app.router.add_patch("/api/chat/folders/{id}", chat.api_chat_folder_update)
    # Auto-generate in the folder modal: returns an emoji, saves nothing.
    app.router.add_post("/api/chat/folders/{id}/icon-preview", chat.api_chat_folder_icon_preview)
    # Atomic multi-folder reorder -- one transaction for a whole sidebar drag or
    # tool renumber, so a partial failure cannot leave a mix of old and new
    # order numbers. Registered BEFORE the "{id}" delete so its literal path is
    # not shadowed by the id parameter.
    app.router.add_post("/api/chat/folders/reorder", chat.api_chat_folder_reorder)
    # Bulk delete of folders that hold no live session (dry run first). A literal
    # path, registered before the "{id}" delete for the same reason as reorder.
    app.router.add_post("/api/chat/folders/cleanup", chat.api_chat_folders_cleanup)
    # The sidebar's "Collapse all folders": one write, same literal-path rule.
    app.router.add_post("/api/chat/folders/collapse-all", chat.api_chat_folders_collapse_all)
    app.router.add_delete("/api/chat/folders/{id}", chat.api_chat_folder_delete)
    app.router.add_patch("/api/chat/slots/{slot}/folder", chat.api_chat_slot_folder)
    app.router.add_patch("/api/chat/slots/{slot}/pin", chat.api_chat_slot_pin)
    app.router.add_patch("/api/chat/slots/{slot}/mutes-opened", chat.api_chat_slot_mutes_opened)
    app.router.add_patch("/api/chat/slots/{slot}/muted", chat.api_chat_slot_muted)
    app.router.add_patch(
        "/api/chat/slots/{slot}/source-links-off", chat.api_chat_slot_source_links_off
    )
    app.router.add_patch("/api/chat/slots/{slot}/todo", chat.api_chat_slot_todo)
    # The whole pinned-session order in one atomic write (sidebar drag and the
    # dashboard MCP's chat_session_pin_move).
    app.router.add_post("/api/chat/pinned-order", chat.api_chat_pinned_order)
    # The manual order of every session (sort "Manual"): the person's browser
    # only, no MCP tool.
    app.router.add_post("/api/chat/manual-order", chat.api_chat_manual_order)
    app.router.add_patch("/api/chat/slots/{slot}/mode", chat.api_chat_slot_mode)
    app.router.add_get(
        "/api/chat/slots/{slot}/environment",
        session_environment_handlers.api_chat_slot_environment_get,
    )
    app.router.add_put(
        "/api/chat/slots/{slot}/environment",
        session_environment_handlers.api_chat_slot_environment_put,
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/environment/browse",
        session_environment_handlers.api_chat_slot_environment_browse,
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/environment/health",
        session_environment_handlers.api_chat_slot_environment_health,
    )
    app.router.add_put(
        "/api/chat/slots/{slot}/environment/file",
        session_environment_handlers.api_chat_slot_environment_file_put,
    )
    # Connected computers (feature preview): the connector socket and the
    # enrolled computers' list, Disconnect and Remove. Every path is literal and under
    # its own /api/connected-computers/ prefix, so nothing here is shadowed.
    # Registered with the preview off too; the handlers import the socket, broker
    # and credential code on first request, never here.
    from kiro_crew.connected_computers.remote_routes import register_all as _connected_computers

    _connected_computers(app)
    app.router.add_post(
        "/api/session-environments/check",
        session_environment_handlers.api_session_environments_check,
    )
    app.router.add_get(
        "/api/session-environments/workspaces",
        session_environment_handlers.api_session_environments_workspaces_get,
    )
    app.router.add_get(
        "/api/session-environments/templates",
        session_environment_handlers.api_session_environments_templates_get,
    )
    # Message pins
    app.router.add_get("/api/chat/pins", chat.api_chat_pins_list)
    app.router.add_post("/api/chat/pins", chat.api_chat_pins_create)
    app.router.add_delete("/api/chat/pins/by-query", chat.api_chat_pins_delete_by_query)
    app.router.add_delete("/api/chat/pins/{id}", chat.api_chat_pins_delete)
    # Tags
    app.router.add_get("/api/chat/tags", chat.api_chat_tags)
    app.router.add_post("/api/chat/tags", chat.api_chat_tag_create)
    app.router.add_post("/api/chat/tags/{id}/adopt", chat.api_chat_tag_adopt)
    app.router.add_patch("/api/chat/tags/{id}", chat.api_chat_tag_update)
    app.router.add_delete("/api/chat/tags/{id}", chat.api_chat_tag_delete)
    app.router.add_put("/api/chat/slots/{slot}/tags", chat.api_chat_slot_tags)
    app.router.add_post("/api/chat/slots/{slot}/drop", chat.api_chat_slot_drop)
    app.router.add_get("/api/chat/tag-columns", chat.api_chat_tag_columns)
    app.router.add_post("/api/chat/tag-columns", chat.api_chat_tag_column_create)
    app.router.add_put("/api/chat/tag-columns/order", chat.api_chat_tag_columns_reorder)
    app.router.add_patch("/api/chat/tag-columns/{id}", chat.api_chat_tag_column_update)
    app.router.add_delete("/api/chat/tag-columns/{id}", chat.api_chat_tag_column_delete)
    app.router.add_post("/api/voice/synthesize", chat.api_voice_synthesize)
    app.router.add_post("/api/voice/cancel", chat_voice.api_voice_cancel)
    chat_voice.register_voice_lifecycle(app)
    app.router.add_get("/api/voice/config", chat.api_voice_config)
    app.router.add_put("/api/voice/config", chat.api_voice_config)
    app.router.add_get("/api/voice/voices", chat.api_voice_voices)
    app.router.add_get("/api/voice/system-voices", chat.api_voice_system_voices)
    app.router.add_post("/api/chat/slots/{slot}/slack-link", chat.api_chat_slot_slack_link)
    app.router.add_post("/api/chat/slots/{slot}/slack-unlink", chat.api_chat_slot_slack_unlink)
    app.router.add_post("/api/chat/slots/{slot}/slack-pause", chat.api_chat_slot_slack_pause)
    app.router.add_post("/api/chat/slots/{slot}/mirror-link", chat.api_chat_slot_mirror_link)
    app.router.add_post("/api/chat/slots/{slot}/mirror-unlink", chat.api_chat_slot_mirror_unlink)
    app.router.add_post("/api/chat/slots/{slot}/mirror-pause", chat.api_chat_slot_mirror_pause)
    app.router.add_get("/api/chat/channel-targets", chat.api_channel_targets)
    app.router.add_get("/api/chat/channel-topics", chat.api_channel_topics)
    app.router.add_get("/api/slack/channels", chat.api_slack_channels)

    # OpenAI-compatible API
    app.router.add_post("/v1/chat/completions", openai_compat.api_completions)
