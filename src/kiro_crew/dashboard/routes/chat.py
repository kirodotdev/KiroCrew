"""Route registration for chat slots, resume, optimizer, follow-up cards, context injection.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import (
    chat,
    chat_follow_default,
    chat_history_prompts,
    chat_history_search,
    chat_threads,
    decision_card_face,
    handlers,
    limit_continue,
    queue_edit_hold,
    session_export,
    session_transfer,
    short_list,
)
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.chat_steering import (
    api_chat_slot_steering,
    api_chat_slot_steering_switch,
)
from kiro_crew.dashboard.handlers.source_providers import (
    api_app_contributors,
    api_issue_search,
    api_issue_source,
    api_pull_request_auto_merge,
    api_pull_request_checks,
    api_pull_request_comment,
    api_pull_request_pending_review,
    api_pull_request_ready,
    api_pull_request_reply,
    api_pull_request_resolve,
    api_pull_request_source,
    api_pull_request_status,
    api_pull_request_status_refresh,
    api_pull_request_submit_review,
    api_pull_request_unresolve,
    api_source_title,
)
from kiro_crew.dashboard.handlers.worktree import api_worktree_create
from kiro_crew.dashboard.remote_dispatch_headroom import api_chat_headroom
from kiro_crew.dashboard.slot_ownership import slot_not_found


async def api_dashboard_card(request: web.Request) -> web.Response:
    """Owner-only read; registering this route never loads the optional producer."""
    denied = await require_owner_dashboard_request(request, "dashboard.card.read")
    if denied is not None:
        return denied
    state = request.app["state"]
    slot = state._slots.get(request.match_info["slot"])
    if slot is None:
        return slot_not_found()
    lifecycle = getattr(state, "_dynamic_cards", None)
    if lifecycle is None:
        return web.json_response(
            {
                "card": None,
                "status": "disabled",
                "published_at": None,
                "content_event_at": None,
                "stale": False,
            }
        )
    return web.json_response(await lifecycle.read(slot))


async def api_chat_slot_work_item_get(request: web.Request) -> web.Response:
    """Remote dispatch's per-slot read, imported on first use, never at boot."""
    from kiro_crew.dashboard.handlers import remote_work_item

    return await remote_work_item.api_chat_slot_work_item_get(request)


async def api_chat_slot_pinned_memory(request: web.Request) -> web.Response:
    """The side panel's pinned-memory read, imported on first use, never at boot."""
    from kiro_crew.dashboard.handlers import pinned_memory_panel

    return await pinned_memory_panel.api_chat_slot_pinned_memory(request)


async def api_chat_work_items_pull(request: web.Request) -> web.Response:
    """Remote dispatch's batch read for one hub conductor, imported on first use."""
    from kiro_crew.dashboard.handlers import remote_work_items_pull

    return await remote_work_items_pull.api_chat_work_items_pull(request)


async def api_chat_slot_work_item_patch(request: web.Request) -> web.Response:
    """Remote dispatch's per-slot decision write, imported on first use, never at boot."""
    from kiro_crew.dashboard.handlers import remote_work_item

    return await remote_work_item.api_chat_slot_work_item_patch(request)


async def api_chat_slot_workflow_launch(request: web.Request) -> web.Response:
    """A chat's Use workflows pick, imported on first use, never at boot."""
    from kiro_crew.dashboard.handlers import chat_workflow_launch

    return await chat_workflow_launch.api_chat_slot_workflow_launch(request)


def register(app: web.Application) -> None:
    """Register the chat routes on *app*."""
    # Chat
    app.router.add_post("/api/chat", chat.api_chat)
    app.router.add_post("/api/source/pull-request", api_pull_request_source)
    app.router.add_post("/api/source/pull-request/checks", api_pull_request_checks)
    app.router.add_post("/api/source/pull-request/status", api_pull_request_status)
    app.router.add_post("/api/source/pull-request/status/refresh", api_pull_request_status_refresh)
    app.router.add_post("/api/source/pull-request/resolve", api_pull_request_resolve)
    app.router.add_post("/api/source/pull-request/unresolve", api_pull_request_unresolve)
    app.router.add_post("/api/source/pull-request/reply", api_pull_request_reply)
    app.router.add_post("/api/source/pull-request/comment", api_pull_request_comment)
    app.router.add_post("/api/source/pull-request/auto-merge", api_pull_request_auto_merge)
    app.router.add_post("/api/source/pull-request/ready", api_pull_request_ready)
    app.router.add_post("/api/source/pull-request/pending-review", api_pull_request_pending_review)
    app.router.add_post("/api/source/pull-request/submit-review", api_pull_request_submit_review)
    app.router.add_post("/api/source/issue", api_issue_source)
    app.router.add_post("/api/source/issues", api_issue_search)
    app.router.add_post("/api/source/title", api_source_title)
    app.router.add_post("/api/source/contributors", api_app_contributors)
    # Remote-dispatch preview: this crew's headroom for a conductor elsewhere.
    # Owner only; 404 while work_ledger.remote_dispatch is off.
    app.router.add_get("/api/chat/headroom", api_chat_headroom)
    app.router.add_get("/api/chat/short-list", short_list.api_chat_short_list)
    app.router.add_get("/api/chat/slots", chat.api_chat_slots)
    app.router.add_post("/api/chat/slots", chat.api_chat_slot_create)
    app.router.add_post("/api/chat/slots/cleanup", chat.api_chat_slots_cleanup)
    app.router.add_post("/api/chat/slots/model", chat.api_chat_slots_model)
    # Settings > Chat > Models: count, then clear, the chats that keep a model of
    # their own. Static segment, so it sits before the ``{slot}`` routes below.
    app.router.add_get(
        "/api/chat/slots/follow-default", chat_follow_default.api_chat_slots_follow_default
    )
    app.router.add_post(
        "/api/chat/slots/follow-default", chat_follow_default.api_chat_slots_follow_default
    )
    # Bulk Resume: the literal sits with cleanup/model, before every ``{slot}``
    # POST below, so aiohttp's registration-order resolution cannot read
    # "resume-all" as a slot name and answer it from a per-slot handler.
    app.router.add_post("/api/chat/slots/resume-all", chat.api_chat_slots_resume_all)
    app.router.add_post("/api/chat/generate-titles", chat.api_chat_slots_generate_titles)
    app.router.add_get("/api/chat/generate-titles", chat.api_chat_slots_generate_titles_status)
    # Static segment BEFORE the ``/api/chat/slots/{slot}`` GET below, for the reason
    # the import route's own note gives: aiohttp resolves in registration order, so a
    # later wildcard would shadow this path and answer it as a slot detail read.
    app.router.add_get("/api/chat/slots/unrestored", chat.api_chat_slots_unrestored)
    # Static segment BEFORE the {slot} routes below, matching the cleanup/model
    # precedent: aiohttp resolves in registration order, so a later
    # ``/api/chat/slots/{slot}`` POST would otherwise shadow this path.
    app.router.add_post("/api/chat/slots/import", session_transfer.api_chat_slot_import)
    app.router.add_get("/api/chat/slots/{slot}", chat.api_chat_slot_detail)
    # Download one session as a file. GET because it changes no conversation --
    # a repeat costs the source nothing. It does flush a dirty slot first, like
    # the tunnel's send, so it is not a pure read of the disk.
    app.router.add_get("/api/chat/slots/{slot}/export", session_export.api_chat_slot_export)
    app.router.add_get("/api/chat/slots/{slot}/summary", chat.api_chat_slot_summary)
    # The chat's history search window: bounded reads that never touch the
    # chat's own loaded window (``chat_history_search``).
    app.router.add_get(
        "/api/chat/slots/{slot}/history/search", chat_history_search.api_chat_slot_history_search
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/history/around", chat_history_search.api_chat_slot_history_around
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/history/counts", chat_history_search.api_chat_slot_history_counts
    )
    # An answered decision card's long page, left out of every chat read above.
    app.router.add_get(
        "/api/chat/slots/{slot}/answered-card/{card_id}/page",
        decision_card_face.api_chat_slot_answered_card_page,
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/card-picture/{name}", decision_card_face.api_chat_slot_card_picture
    )
    # The composer's ↑/↓ recall: the last sent prompts (``chat_history_prompts``).
    app.router.add_get(
        "/api/chat/slots/{slot}/history/prompts", chat_history_prompts.api_chat_slot_history_prompts
    )
    # Remote dispatch (Feature Preview): a hub reads and steers the work item this
    # crew's slot was born bound to. 404 with the preview off.
    # The side panel's Pinned memory item: this chat's pins, whole; writes nothing.
    app.router.add_get("/api/chat/slots/{slot}/pinned-memory", api_chat_slot_pinned_memory)
    app.router.add_get("/api/chat/slots/{slot}/work-item", api_chat_slot_work_item_get)
    app.router.add_patch("/api/chat/slots/{slot}/work-item", api_chat_slot_work_item_patch)
    # The same read for every item one hub conductor holds here, in one call.
    app.router.add_post("/api/chat/work-items/pull", api_chat_work_items_pull)
    app.router.add_get("/api/chat/slots/{slot}/dashboard-card", api_dashboard_card)
    # Same path, POST: reading a summary must stay free of side effects, so
    # generating one is a separate verb rather than a query flag on the GET.
    app.router.add_post("/api/chat/slots/{slot}/summary", chat.api_chat_slot_summary_generate)
    app.router.add_get("/api/chat/slots/{slot}/source-links", chat.api_chat_slot_source_links)
    # DELETE one chip: registered before the {slot} DELETE below so the more
    # specific path wins aiohttp's registration-order resolution.
    app.router.add_delete(
        "/api/chat/slots/{slot}/source-links/{identity}",
        chat.api_chat_slot_source_link_unlink,
    )
    app.router.add_post("/api/chat/slots/{slot}/stop", chat.api_chat_slot_stop)
    app.router.add_post("/api/chat/slots/{slot}/interrupt", chat.api_chat_slot_interrupt)
    app.router.add_post("/api/chat/slots/{slot}/end-wait", chat.api_chat_slot_end_wait)
    # Deliberately NOT /resume — that path is already taken by "open a history
    # session into a tab" (api_chat_slot_resume) and means something else.
    app.router.add_post("/api/chat/slots/{slot}/continue", chat.api_chat_slot_continue)
    # One continue, held until the usage limit the chat stopped on resets.
    app.router.add_post(
        "/api/chat/slots/{slot}/limit-continue", limit_continue.api_chat_slot_limit_continue
    )
    app.router.add_delete(
        "/api/chat/slots/{slot}/limit-continue",
        limit_continue.api_chat_slot_limit_continue_cancel,
    )
    app.on_cleanup.append(limit_continue.cancel_all)
    app.router.add_delete(
        "/api/chat/slots/{slot}/queue/{queue_id}", chat.api_chat_slot_queue_cancel
    )
    app.router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", chat.api_chat_slot_queue_edit)
    app.router.add_post(
        "/api/chat/slots/{slot}/queue/{queue_id}/editing",
        queue_edit_hold.api_chat_slot_queue_editing,
    )
    app.router.add_put("/api/chat/slots/{slot}/queue/order", chat.api_chat_slot_queue_reorder)
    app.router.add_post(
        "/api/chat/slots/{slot}/steers/{mid}/retract", chat.api_chat_slot_steer_retract
    )
    app.router.add_get("/api/chat/slots/{slot}/close-preview", chat.api_chat_slot_close_preview)
    app.router.add_delete("/api/chat/slots/{slot}", chat.api_chat_slot_delete)
    app.router.add_post("/api/chat/slots/{slot}/discard", chat.api_chat_slot_discard)
    app.router.add_post(
        "/api/chat/slots/{slot}/reset-conversation", chat.api_chat_slot_reset_conversation
    )
    app.router.add_post("/api/chat/slots/{slot}/repair-images", chat.api_chat_slot_repair_images)
    app.router.add_post("/api/chat/slots/{slot}/agent", chat.api_chat_slot_agent)

    # Optimizer
    app.router.add_post("/api/optimizer/optimize", handlers.handle_optimize)
    app.router.add_get("/api/optimizer/instructions", handlers.handle_optimizer_instructions)
    app.router.add_post("/api/chat/slots/{slot}/model", chat.api_chat_slot_model)
    app.router.add_get("/api/chat/slots/{slot}/autocompact", chat.api_chat_slot_autocompact)
    app.router.add_post("/api/chat/slots/{slot}/autocompact", chat.api_chat_slot_autocompact)
    app.router.add_get("/api/chat/slots/{slot}/turn-timeout", chat.api_chat_slot_turn_timeout)
    app.router.add_post("/api/chat/slots/{slot}/turn-timeout", chat.api_chat_slot_turn_timeout)
    app.router.add_post(
        "/api/chat/slots/{slot}/reasoning-effort", chat.api_chat_slot_reasoning_effort
    )
    app.router.add_get(
        "/api/chat/slots/{slot}/selection-capabilities",
        chat.api_chat_slot_selection_capabilities,
    )
    app.router.add_get("/api/chat/slots/{slot}/steering", api_chat_slot_steering)
    app.router.add_post("/api/chat/slots/{slot}/ultracode", chat.api_chat_slot_ultracode)
    app.router.add_post("/api/chat/slots/{slot}/fast", chat.api_chat_slot_fast_mode)
    app.router.add_post("/api/chat/slots/{slot}/auto-mode", chat.api_chat_slot_auto_mode)
    app.router.add_post("/api/chat/slots/{slot}/approve-for-me", chat.api_chat_slot_approve_for_me)
    app.router.add_post("/api/chat/slots/{slot}/workflow-launch", api_chat_slot_workflow_launch)
    app.router.add_put("/api/chat/slots/{slot}/steering", api_chat_slot_steering_switch)
    app.router.add_post("/api/chat/slots/{slot}/workspace", chat.api_chat_slot_workspace)
    app.router.add_post("/api/chat/slots/{slot}/reload", chat.api_chat_slot_reload)
    app.router.add_post("/api/chat/slots/{slot}/project", chat.api_chat_slot_project)
    # Follow-up suggestion card (suggest_followup MCP tool -> card below composer)
    app.router.add_post("/api/chat/slots/{slot}/followup", chat.api_chat_slot_followup)
    app.router.add_post("/api/worktree/create", api_worktree_create)
    app.router.add_get("/api/recent-projects", chat.api_recent_projects)
    # Favourited project directories: the picker's third tab. Separate persistence from
    # the recents list above (see _favorite_projects_path), so the three verbs are their
    # own handlers rather than a flag on the recents read.
    app.router.add_get("/api/favorite-projects", chat.api_favorite_projects)
    app.router.add_post("/api/favorite-projects", chat.api_favorite_project_add)
    app.router.add_delete("/api/favorite-projects", chat.api_favorite_project_remove)
    app.router.add_patch("/api/chat/slots/{slot}/color", chat.api_chat_slot_color)
    # Context injection (App Kit — silent background context)
    app.router.add_post("/api/chat/slots/{slot}/context", chat.api_chat_slot_context)
    # Note — visible transcript line + silent next-turn context, no LLM turn
    app.router.add_post("/api/chat/slots/{slot}/note", chat.api_chat_slot_note)
    app.router.add_post("/api/chat/slots/{slot}/fork", chat.api_chat_slot_fork)
    # Merge a fork back into its parent: draft a summary, then write it there.
    app.router.add_post(
        "/api/chat/slots/{slot}/merge-back/draft", chat.api_chat_slot_merge_back_draft
    )
    app.router.add_post("/api/chat/slots/{slot}/merge-back", chat.api_chat_slot_merge_back)
    # Reply threads on a crewmate chat message. The literal ``/threads`` summary
    # is registered before the ``{mid}`` pattern that would otherwise capture
    # "threads" as an id, per this module's ordering rule.
    app.router.add_get("/api/chat/threads", chat_threads.api_chat_threads_summary)
    app.router.add_get("/api/chat/threads/{mid}", chat_threads.api_chat_thread_detail)
    app.router.add_post("/api/chat/threads/{mid}/reply", chat_threads.api_chat_thread_reply)
    app.router.add_get("/api/chat/side/tools", handlers.api_side_tools)
    app.router.add_get("/api/chat/slots/{slot}/side", handlers.api_side_state)
    # Promote an ephemeral (incognito/temporary) slot to persistent — forks
    # the whole transcript into a new persistent slot, leaving the original
    # untouched. Dashboard-only, human-initiated; no MCP/CLI surface — see
    # chat_fork.api_chat_slot_promote.
    app.router.add_post("/api/chat/slots/{slot}/promote", chat.api_chat_slot_promote)
    app.router.add_post("/api/chat/slots/{slot}/side/open", handlers.api_side_open)
    app.router.add_post("/api/chat/slots/{slot}/side/turn", handlers.api_side_turn)
    app.router.add_post("/api/chat/slots/{slot}/side/stop", handlers.api_side_stop)
    app.router.add_post("/api/chat/slots/{slot}/side/close", handlers.api_side_close)
    app.router.add_delete(
        "/api/chat/slots/{slot}/side/queue/{queue_id}",
        handlers.api_side_queue_cancel,
    )
    app.router.add_patch(
        "/api/chat/slots/{slot}/side/queue/{queue_id}",
        handlers.api_side_queue_edit,
    )
