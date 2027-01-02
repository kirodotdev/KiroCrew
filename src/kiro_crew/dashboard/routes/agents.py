"""Route registration for workspaces, agents, agent CRUD, edition capability agents,
the crew roster, and the shared appearance library.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from typing import Awaitable, Callable

from aiohttp import web

from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.handlers import (
    agent_templates,
    bot_channel_list,
    bot_channels,
    member_export,
    member_held_limits,
)
from kiro_crew.dashboard.handlers.agent_catalog import api_agent_catalog


def register(app: web.Application) -> None:
    """Register the agents routes on *app*."""
    # Workspaces
    app.router.add_get("/api/workspaces", handlers.api_workspaces)
    app.router.add_post("/api/workspaces", handlers.api_workspaces_create)
    app.router.add_put("/api/workspaces/{name}", handlers.api_workspaces_update)
    app.router.add_delete("/api/workspaces/{name}", handlers.api_workspaces_delete)
    # Agents
    app.router.add_get("/api/agents/catalog", api_agent_catalog)
    app.router.add_get("/api/agents/installed", handlers.api_agents_installed)
    # The templates tab: roster with editability + references, create, delete.
    app.router.add_get("/api/agents/templates", agent_templates.api_agent_templates)
    app.router.add_post("/api/agents/templates", agent_templates.api_agent_template_create)
    app.router.add_get("/api/models", handlers.api_models)
    app.router.add_get("/api/effort-levels", handlers.api_effort_levels)
    app.router.add_get("/api/slash-commands", handlers.api_slash_commands)
    app.router.add_get("/api/agents/detail/{name}", handlers.api_agent_detail)
    app.router.add_patch("/api/agents/detail/{name}", handlers.api_agent_detail)
    app.router.add_delete("/api/agents/detail/{name}", agent_templates.api_agent_template_delete)
    app.router.add_post("/api/agents/detail/{name}/fork", handlers.api_agent_fork)
    app.router.add_post("/api/agents/detail/{name}/publish", handlers.api_agent_publish)
    app.router.add_post("/api/agents/detail/{name}/reset", handlers.api_agent_reset)
    from kiro_crew.dashboard.handlers.agent_capabilities import (
        api_member_capabilities,
        api_member_capabilities_detach,
    )

    app.router.add_get("/api/agents/{name}/capabilities", api_member_capabilities)
    app.router.add_post("/api/agents/{name}/capabilities/preview", api_member_capabilities)
    app.router.add_post("/api/agents/{name}/capabilities/detach", api_member_capabilities_detach)
    app.router.add_put("/api/agents/{name}/capabilities", api_member_capabilities)
    from kiro_crew.dashboard.handlers.member_worker_kit import api_member_worker_kit

    app.router.add_get("/api/agents/{name}/worker-kit", api_member_worker_kit)
    app.router.add_post("/api/agents/{name}/worker-kit/preview", api_member_worker_kit)
    app.router.add_put("/api/agents/{name}/worker-kit", api_member_worker_kit)
    # Kiro Crew Agent CRUD
    app.router.add_get("/api/agents", handlers.api_kirocrew_agents)
    app.router.add_get("/api/agents/resolved-model", handlers.api_kirocrew_agent_resolved_model)
    app.router.add_post("/api/agents", handlers.api_kirocrew_agents_create)
    app.router.add_post("/api/agents/sync", handlers.api_kirocrew_agents_sync)
    # Body-form route registered first: PUT /api/agents with name in JSON body,
    # the proxy-safe alternative for crew names that contain characters needing
    # percent-encoding. Must precede the path-form route so aiohttp resolves
    # the literal path /api/agents without the {name} variable pattern.
    app.router.add_put("/api/agents", handlers.api_kirocrew_agent_update)
    app.router.add_put("/api/agents/{name}", handlers.api_kirocrew_agent_update)
    app.router.add_delete("/api/agents/{name}", handlers.api_kirocrew_agent_delete)
    # Per-crew uploaded avatar (the "image" tier; file under the data home,
    # served through the authenticated API so remote dashboards work)
    app.router.add_get("/api/agents/{name}/avatar", handlers.api_kirocrew_agent_avatar_get)
    app.router.add_post("/api/agents/{name}/avatar", handlers.api_kirocrew_agent_avatar_upload)
    # The same crew routes with the name as a base64url segment, for a name a
    # path-normalising proxy would decode into a bare space and answer 502 on
    # (`kiro_crew/agent_url_path.py`). Same handlers, so the same
    # owner gate. aiohttp tries the longer static prefix `/api/agents/b64`
    # first whatever the order here, so what keeps a crew named `b64` on its
    # own routes is that no twin shares a method AND segment pattern with a
    # path-form route (`test_no_b64_twin_shadows_a_path_form_route`).
    app.router.add_delete("/api/agents/b64/{name_b64}", handlers.api_kirocrew_agent_delete)
    app.router.add_get("/api/agents/b64/{name_b64}/avatar", handlers.api_kirocrew_agent_avatar_get)
    app.router.add_post(
        "/api/agents/b64/{name_b64}/avatar", handlers.api_kirocrew_agent_avatar_upload
    )
    app.router.add_get("/api/agents/b64/{name_b64}/capabilities", api_member_capabilities)
    app.router.add_post("/api/agents/b64/{name_b64}/capabilities/preview", api_member_capabilities)
    app.router.add_post(
        "/api/agents/b64/{name_b64}/capabilities/detach", api_member_capabilities_detach
    )
    app.router.add_put("/api/agents/b64/{name_b64}/capabilities", api_member_capabilities)
    app.router.add_get("/api/agents/b64/{name_b64}/worker-kit", api_member_worker_kit)
    app.router.add_post("/api/agents/b64/{name_b64}/worker-kit/preview", api_member_worker_kit)
    app.router.add_put("/api/agents/b64/{name_b64}/worker-kit", api_member_worker_kit)
    # Edition capability agents
    app.router.add_get("/api/capability/agents", handlers.api_capability_agents_list)
    app.router.add_post("/api/capability/agents/install", handlers.api_capability_agents_install)
    app.router.add_post(
        "/api/capability/agents/uninstall", handlers.api_capability_agents_uninstall
    )
    # Edition capability plugins (agent-client integrations + drift reconcile)
    app.router.add_get("/api/capability/plugins", handlers.api_capability_plugins_list)
    app.router.add_post("/api/capability/plugins/sync", handlers.api_capability_plugins_sync)
    # Crew Members (roster + per-member pinned DM thread)
    app.router.add_get("/api/members", handlers.api_members)
    app.router.add_post("/api/members/{slug}/thread", handlers.api_member_thread)
    app.router.add_post("/api/members/{slug}/greet", handlers.api_member_greet)
    app.router.add_post("/api/members/{slug}/fresh-start", handlers.api_member_fresh_start)
    app.router.add_get("/api/members/{slug}/activity", handlers.api_member_activity)
    app.router.add_get("/api/members/{slug}/projections", handlers.api_member_projections)
    app.router.add_get("/api/members/{slug}/briefing", handlers.api_member_briefing)
    app.router.add_get("/api/members/{slug}/rules", handlers.api_member_rules_get)
    # An app's wake (`permissions.bots: wake`, handlers/members_app.py): app tokens only.
    app.router.add_post("/api/members/{slug}/wake", handlers.api_member_wake)
    app.router.add_put("/api/members/{slug}/rules", handlers.api_member_rules_put)
    # A Bot's own Soul (owner only; handlers/members_soul.py).
    app.router.add_get("/api/members/{slug}/soul", handlers.api_member_soul_get)
    app.router.add_put("/api/members/{slug}/soul", handlers.api_member_soul_put)
    # A Bot's channel connections (owner only, writes local only; handlers/bot_channels.py).
    bot_channels.register(app)
    # The public Slack channels a Bot's connection is in (owner only).
    bot_channel_list.register(app)

    # A Bot's writing style (the machine owner only: the members.writing_style row of
    # shared_crew/teammate_rules.py; handlers/members_writing_style.py).
    # The handler is read per request, so registration does not load its lazy owner.
    def _writing_style(name: str) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def _dispatch(request: web.Request) -> web.StreamResponse:
            return await getattr(handlers, name)(request)

        _dispatch.__name__ = _dispatch.__qualname__ = name
        return _dispatch

    app.router.add_get(
        "/api/members/{slug}/writing-style", _writing_style("api_member_writing_style_get")
    )
    app.router.add_put(
        "/api/members/{slug}/writing-style", _writing_style("api_member_writing_style_put")
    )
    app.router.add_delete(
        "/api/members/{slug}/writing-style", _writing_style("api_member_writing_style_delete")
    )
    # A Bot's held limits and their release (owner or Shared Crew teammate only).
    app.router.add_get(
        "/api/members/{slug}/held-limits", member_held_limits.api_member_held_limits_get
    )
    app.router.add_post(
        "/api/members/{slug}/held-limits/release",
        member_held_limits.api_member_held_limits_release,
    )
    # Export one crewmate as a .crewmate file (rfc-crewmate-share.md §5.3): owner-only.
    app.router.add_post("/api/members/{slug}/export", member_export.api_member_export)
    app.router.add_post(
        "/api/members/{slug}/export/lessons-draft", member_export.api_member_export_lessons_draft
    )
    # Crewmate teams (a name + an ordered member list; the Crewmates page's
    # roster grouping and team view). Same dashboard-only posture as the
    # members routes; the writes are owner actions.
    app.router.add_get("/api/teams", handlers.api_teams_list)
    app.router.add_post("/api/teams", handlers.api_teams_create)
    app.router.add_put("/api/teams/{id}", handlers.api_teams_update)
    app.router.add_delete("/api/teams/{id}", handlers.api_teams_delete)

    # Crew appearance library: the dashboard's own pack store, separate from
    # Crew Companion's. On the dashboard router so a crew's face renders while
    # that app is disabled or absent.
    #
    # Literals before the {id} pattern: aiohttp resolves in registration order,
    # so `/api/appearances/import` registered after `/api/appearances/{id}`
    # would be swallowed by it.
    app.router.add_get("/api/appearances", handlers.api_appearances_list)
    app.router.add_post("/api/appearances/import", handlers.api_appearances_import)
    app.router.add_post("/api/appearances/petdex/fetch", handlers.api_appearances_petdex_fetch)
    app.router.add_get("/api/appearances/{id}", handlers.api_appearance_detail)
    app.router.add_delete("/api/appearances/{id}", handlers.api_appearance_delete)
    app.router.add_get("/api/appearances/{id}/slot/{slot}", handlers.api_appearance_slot)
    app.router.add_get("/api/appearances/{id}/sound/{state}", handlers.api_appearance_sound)
