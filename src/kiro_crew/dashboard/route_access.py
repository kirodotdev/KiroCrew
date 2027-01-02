"""The label an HTTP route of the gateway can carry: an action name and a tier.

A :class:`RouteAccess` says what a route does (for example ``widgets.reset``) and how long its
request and response shape is promised. :data:`ROUTES` records the labels, keyed by
method and path pattern.

The table is separate from route registration on purpose. One handler can serve two
routes, so a label on the handler would be ambiguous, and registration runs on the
gateway boot path, where a label must cost nothing.

No request reads this module: it decides nothing about who may call a route.
``test/test_route_access_labels.py`` holds the registered routes against it.
Rules for picking a name and a tier: ``docs/system-specs/modules/route-access.md``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from kiro_crew.dashboard import crew_api_chat_names

__all__ = [
    "ACTION_NAME_RE",
    "PREVIEW",
    "ROUTES",
    "STABLE",
    "TIERS",
    "UNSTABLE",
    "RouteAccess",
]

# Request and response shapes only gain fields.
STABLE: Final = "stable"
# The shape is nearly settled; small changes are possible.
PREVIEW: Final = "preview"
# No promise: the shape changes whenever the dashboard needs it to.
UNSTABLE: Final = "unstable"

TIERS: Final = frozenset({STABLE, PREVIEW, UNSTABLE})

# ``<area>.<verb>``: lower-case parts joined by dots, at least two of them.
ACTION_NAME_RE: Final = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")


@dataclass(frozen=True)
class RouteAccess:
    """One route's action name and stability tier."""

    action: str
    tier: str


# Keyed by (METHOD, path pattern). The pattern is the route's canonical path: the path
# as registered, with any regex dropped from a ``{name:regex}`` segment. A HEAD route
# registered beside a GET route of the same path takes the GET route's entry.
# Who may call a route is decided by its handler; the comment beside an entry only
# records it, in two terms:
# * "Owner dashboard only": the owner gate (``is_owner_dashboard_request``). The
#   dashboard owner passes, and so does an admitted Shared Crew teammate, except on the
#   routes ``shared_crew.teammate_access.is_owner_only_for_teammates`` lists.
# * "Machine owner only": the host owner (``is_host_owner_dashboard_request``). A
#   Shared Crew teammate is refused.
ROUTES: Final[dict[tuple[str, str], RouteAccess]] = {
    ("GET", "/api/automations"): RouteAccess("automations.read", UNSTABLE),
    # Owner dashboard only (handlers/mcp_apps.py): the render payload of a tool row
    # whose MCP App was claimed, after the claim names that row.
    ("POST", "/api/mcp-apps/rebuild"): RouteAccess("mcp_apps.rebuild", UNSTABLE),
    # A script cron bound to a Bot, checked by the handler itself
    # (handlers/agent_panel_read_door.py): reads that Bot's applied Dashboard page.
    ("GET", "/api/agent-panel/dashboard/read"): RouteAccess("agent_panel.dashboard.read", UNSTABLE),
    # Any program holding a webhook connection's token, checked by the handler itself
    # (handlers/webhook_connections.py). Outside callers build on it.
    ("POST", "/api/hooks/send"): RouteAccess("hooks.send", PREVIEW),
    # Owner dashboard only (same module). The answer carries the new secret once.
    ("POST", "/api/webhooks/tokens/{token_id}/rotate"): RouteAccess(
        "webhooks.tokens.rotate", UNSTABLE
    ),
    # The owner gate, which a Shared Crew teammate passes too (handlers/event_watches.py).
    # A watch may hold a command the gateway runs, so no agent or app reaches these.
    ("GET", "/api/watches"): RouteAccess("watches.list", UNSTABLE),
    ("POST", "/api/watches"): RouteAccess("watches.create", UNSTABLE),
    ("GET", "/api/watches/tools"): RouteAccess("watches.tools", UNSTABLE),
    ("POST", "/api/watches/test"): RouteAccess("watches.test", UNSTABLE),
    ("PATCH", "/api/watches/{watch_id}"): RouteAccess("watches.update", UNSTABLE),
    ("DELETE", "/api/watches/{watch_id}"): RouteAccess("watches.delete", UNSTABLE),
    # A chat's schedules, for the nudge popover (handlers/chat_schedules.py): the owner
    # gate, or an app token for its own slot, as the /api/autonudge writes.
    ("GET", "/api/chat-schedules/slot/{slot_key}"): RouteAccess("chat_schedules.list", UNSTABLE),
    ("PATCH", "/api/chat-schedules/slot/{slot_key}/{job_id}"): RouteAccess(
        "chat_schedules.update", UNSTABLE
    ),
    ("DELETE", "/api/chat-schedules/slot/{slot_key}/{job_id}"): RouteAccess(
        "chat_schedules.delete", UNSTABLE
    ),
    ("POST", "/api/chat-schedules/slot/{slot_key}/{job_id}/run"): RouteAccess(
        "chat_schedules.run", UNSTABLE
    ),
    # Strict internal paths: the ``webhook_connection`` tool's gateway legs, called with
    # the internal secret for an attested session (same module). A session reaches only
    # connections it made, each bound to its own chat.
    ("GET", "/api/webhook-connections"): RouteAccess("webhook_connections.list", UNSTABLE),
    ("POST", "/api/webhook-connections"): RouteAccess("webhook_connections.create", UNSTABLE),
    ("POST", "/api/webhook-connections/rotate"): RouteAccess(
        "webhook_connections.rotate", UNSTABLE
    ),
    ("POST", "/api/webhook-connections/remove"): RouteAccess(
        "webhook_connections.remove", UNSTABLE
    ),
    # Owner dashboard only (handlers/strands_provider_check.py): one tool-call
    # request to a saved Strands provider entry's base URL, with the owner's key.
    ("POST", "/api/strands-providers/test"): RouteAccess("strands_providers.test", UNSTABLE),
    # Owner dashboard only (same module): the model list of that entry's base URL.
    ("POST", "/api/strands-providers/models"): RouteAccess("strands_providers.models", UNSTABLE),
    # Owner dashboard only (handlers/strands_python_env.py): the Strands project
    # environment's readiness and package releases, and the job that installs them.
    ("GET", "/api/strands-python-env"): RouteAccess("strands_python_env.read", UNSTABLE),
    ("POST", "/api/strands-python-env/install"): RouteAccess(
        "strands_python_env.install", UNSTABLE
    ),
    # Owner dashboard only (handlers/job_deny_rules.py): allow a deny rule for one
    # cron job, remove it, or allow it once and run the job now.
    ("PUT", "/api/crons/{job_id}/deny-rules"): RouteAccess("crons.deny_rules.write", UNSTABLE),
    # Owner dashboard only (handlers/deny_scope_route.py), and not a teammate's
    # (``security_policy.write``). The write sets deny rules' scope stops in the
    # keystone denied_commands.json.
    ("PATCH", "/api/security/denied-commands/scope"): RouteAccess(
        "security.denied_commands.scope", UNSTABLE
    ),
    # Owner dashboard only (handlers/soft_confirm_rows.py). The write turns one
    # soft-confirm row on or off in the keystone denied_commands.json.
    ("GET", "/api/security/soft-confirm"): RouteAccess("security.soft_confirm.list", UNSTABLE),
    ("PATCH", "/api/security/soft-confirm/{id}"): RouteAccess(
        "security.soft_confirm.toggle", UNSTABLE
    ),
    ("PATCH", "/api/security/soft-confirm-all"): RouteAccess("security.soft_confirm.all", UNSTABLE),
    ("PATCH", "/api/security/soft-confirm-allows"): RouteAccess(
        "security.soft_confirm.allow", UNSTABLE
    ),
    # Owner dashboard only, a Shared Crew teammate included (handlers/tool_grants.py).
    # Saves on the server's own MCP entry whether a tool it gains later asks first.
    ("POST", "/api/security/tool-grants/later"): RouteAccess(
        "security.tool_grants.later", UNSTABLE
    ),
    # Owner dashboard only, a Shared Crew teammate included; app tokens refused
    # (handlers/decision_cards.py). The answer itself goes through POST /api/chat.
    ("GET", "/api/decision-cards"): RouteAccess("decision_cards.read", UNSTABLE),
    ("GET", "/api/decision-cards/{card_id}/frame"): RouteAccess(
        "decision_cards.frame.read", UNSTABLE
    ),
    ("GET", "/api/decision-cards/{card_id}/picture/{name}"): RouteAccess(
        "decision_cards.picture.read", UNSTABLE
    ),
    # Strict internal paths: a Bot's own tool, for its attested DM thread only
    # (handlers/decision_cards.py).
    ("POST", "/api/agent-decision/open"): RouteAccess("decision_cards.open", UNSTABLE),
    ("POST", "/api/agent-decision/{card_id}/withdraw"): RouteAccess(
        "decision_cards.withdraw", UNSTABLE
    ),
    # The tray's command cards: a Bot's picture for its own command, and the owner's read of it.
    ("POST", "/api/agent-decision/command-picture"): RouteAccess(
        "decision_cards.command_picture", UNSTABLE
    ),
    ("GET", "/api/command-cards/{slot}/face"): RouteAccess("decision_cards.face.read", UNSTABLE),
    ("POST", "/api/agent-decision/list"): RouteAccess("decision_cards.list_own", UNSTABLE),
    # A pod's own gateway process on this gateway's unix socket, while the
    # pod_host_sign_in preview is on (handlers/pod_host_sign_in.py).
    ("POST", "/api/pods/host-sign-in/token"): RouteAccess("pods.host_sign_in.token", PREVIEW),
    ("POST", "/api/pods/host-sign-in/refused"): RouteAccess("pods.host_sign_in.refused", PREVIEW),
    # The machine owner, or an app granted the routes for the mode only
    # (handlers/pod_sign_in.py). No response carries the key.
    ("GET", "/api/pods/sign-in"): RouteAccess("pods.sign_in.read", UNSTABLE),
    ("POST", "/api/pods/sign-in"): RouteAccess("pods.sign_in.save", UNSTABLE),
    ("POST", "/api/pods/sign-in/remove"): RouteAccess("pods.sign_in.remove", UNSTABLE),
    # Owner dashboard only, refused in the LTS edition
    # (handlers/worker_guidance_chip.py). Read-only.
    ("GET", "/api/crew-board/guidance"): RouteAccess("crew_board.guidance.read", PREVIEW),
    # Strict internal path: the ``app_store_search`` tool's read leg, called with the
    # internal secret; a loopback cookie also reaches it (apps/routes_registry.py).
    ("GET", "/api/app-store/search"): RouteAccess("app_store.search", UNSTABLE),
    # Strict internal path: the ``aws_access`` tool's gateway leg, called with the
    # internal secret for an attested session (handlers/aws_access.py). It confirms an
    # AWS identity only against an approval the permission gate recorded.
    ("POST", "/api/aws-access"): RouteAccess("aws.access.confirm", UNSTABLE),
    # Strict internal path, Unix socket only, the gateway owner's own processes: an
    # agent runtime's stdio bridge relays one MCP message over the gateway's shared
    # upstream session, or forgets its downstream session (mcp_gateway/remote_share.py).
    ("POST", "/api/remote-mcp-share"): RouteAccess("mcp.remote_share.relay", UNSTABLE),
    ("DELETE", "/api/remote-mcp-share"): RouteAccess("mcp.remote_share.forget", UNSTABLE),
    # Strict internal path: the ``permissions`` tool's gateway leg, called with the
    # internal secret for an attested session (handlers/permissions.py). It posts a
    # card and stores nothing; only the owner's press in Slack stores a role or a line.
    ("POST", "/api/slack/permissions"): RouteAccess("slack.permissions.ask", UNSTABLE),
    # Strict internal path: the schedule tools' gateway leg (handlers/automation.py). It
    # sets, lists and cancels schedules of the caller's own attested chat, and no other.
    ("POST", "/api/automation"): RouteAccess("chat.automation", UNSTABLE),
    # Strict internal paths: the knowledge tools' gateway legs, called with the
    # internal secret (handlers/knowledge_agent_context.py). ``agent-scope`` names
    # the calling bot from its attested session; ``agent-search`` searches as that
    # reader; ``agent-remove-source`` removes a source that is that bot's alone.
    ("GET", "/api/knowledge/agent-scope"): RouteAccess("knowledge.agent_scope.read", UNSTABLE),
    ("POST", "/api/knowledge/agent-search"): RouteAccess("knowledge.agent_search.read", UNSTABLE),
    ("POST", "/api/knowledge/agent-remove-source"): RouteAccess(
        "knowledge.agent_source.remove", UNSTABLE
    ),
    # Strict internal path: the ``propose_hook`` tool's gateway leg, called with the
    # internal secret for an attested session; it raises a card and writes nothing
    # (handlers/request_hook.py).
    ("POST", "/api/cards/agent/request-hook"): RouteAccess("cards.request_hook", UNSTABLE),
    # Internal secret only (strict internal; dashboard/handlers/app_agent_tools.py).
    ("GET", "/api/app-tools/list"): RouteAccess("apps.agent_tools.list", UNSTABLE),
    # Strict internal path: an app tool's request for an owner action, posted by the
    # ``kirocrew-core`` server for an attested chat (handlers/owner_actions.py). It asks
    # the owner there, or performs what a grant or a no-question read covers.
    ("POST", "/api/owner-actions/agent/request"): RouteAccess("owner_actions.request", UNSTABLE),
    # The one step of an ``owner.action`` card: only a step the change-card hook admitted
    # for the owner's own press runs it (handlers/owner_actions.py).
    ("POST", "/api/owner-actions/perform"): RouteAccess("owner_actions.perform", UNSTABLE),
    # Standing grants for an app's owner actions (handlers/owner_actions.py): read and
    # ended on the owner's own session, made only as the step of a grant card.
    ("GET", "/api/owner-actions/grants"): RouteAccess("owner_actions.grants.read", UNSTABLE),
    ("POST", "/api/owner-actions/grants"): RouteAccess("owner_actions.grants.make", UNSTABLE),
    ("POST", "/api/owner-actions/grants/revoke"): RouteAccess(
        "owner_actions.grants.revoke", UNSTABLE
    ),
    # Strict internal path: the ``pinned_memory`` tool's gateway leg, called with
    # the internal secret for an attested session (handlers/pinned_memory.py). It
    # reads and changes only that session's pinned memory.
    ("POST", "/api/pinned-memory"): RouteAccess("memory.pinned_memory.change", UNSTABLE),
    # Strict internal path: the ``memory_rate`` tool's gateway leg, called with the
    # internal secret for the caller's own session (handlers/memory_rate.py). It
    # writes one verdict on a memory of that session's own store.
    ("POST", "/api/memory/rate"): RouteAccess("memory.rate", UNSTABLE),
    # Strict internal path: the ``submit_result`` tool's gateway leg, called with the
    # internal secret for an attested session (handlers/crew_api_turn_result.py). It
    # keeps a result only for that session's own ``json_schema`` turn.
    ("POST", "/api/crew-api/turn-result"): RouteAccess("crew_api.turn_result.submit", UNSTABLE),
    # Strict internal paths: the desktop agent's session tools, called with the internal
    # secret for a desktop agent chat's attested session only
    # (handlers/desktop_agent_sessions_routes.py). They read the owner's sessions, or
    # bring the main window up on one; none sends to a session or changes a setting.
    ("GET", "/api/desktop-agent-sessions/overview"): RouteAccess(
        "desktop_agent.sessions.overview", UNSTABLE
    ),
    ("GET", "/api/desktop-agent-sessions/find"): RouteAccess(
        "desktop_agent.sessions.find", UNSTABLE
    ),
    ("POST", "/api/desktop-agent-sessions/open"): RouteAccess(
        "desktop_agent.sessions.open", UNSTABLE
    ),
    # Strict internal paths, as above: they draw on the owner's screen, or take that away
    # (handlers/desktop_agent_screen_routes.py). They read no window's content.
    ("POST", "/api/desktop-agent-screen/draw"): RouteAccess("desktop_agent.screen.draw", UNSTABLE),
    ("POST", "/api/desktop-agent-screen/clear"): RouteAccess(
        "desktop_agent.screen.clear", UNSTABLE
    ),
    ("POST", "/api/desktop-agent-screen/clear-items"): RouteAccess(
        "desktop_agent.screen.clear_items", UNSTABLE
    ),
    # Strict internal path: asked by the tool servers with the internal secret
    # (handlers/crew_api_remote_record.py). It answers one boolean and writes nothing.
    ("GET", "/api/crew-api/remote-credential-record"): RouteAccess(
        "crew_api.remote_credential_record.read", UNSTABLE
    ),
    # Owner dashboard only (require_owner_dashboard_request in
    # handlers/office_deck.py): a deck's bytes, served after its text is screened.
    ("GET", "/api/file-office-deck"): RouteAccess("files.office_deck.read", UNSTABLE),
    # Owner or the session itself.
    ("PUT", "/api/lessons/trigger"): RouteAccess("lessons.trigger", UNSTABLE),
    # Strict internal path: the ``select_crew`` tool's gateway leg, called with the
    # internal secret for an attested session (handlers/member_routing.py). It only
    # records that session's routing decision in the member's activity log.
    ("POST", "/api/member-routing/decision"): RouteAccess("member.routing.decision", UNSTABLE),
    # App token, owner dashboard or internal caller may read (apps/browser_sites_routes.py).
    ("GET", "/api/apps/{name}/browser-sites"): RouteAccess("apps.browser_sites.read", UNSTABLE),
    # Owner dashboard only: 403 for an app token and an internal caller.
    ("POST", "/api/apps/{name}/browser-sites"): RouteAccess("apps.browser_sites.change", UNSTABLE),
    # Owner dashboard only, the read too: 403 for an app token and an internal caller
    # (apps/owner_ceilings_routes.py).
    ("GET", "/api/apps/{name}/owner-ceilings"): RouteAccess("apps.owner_ceilings.read", UNSTABLE),
    ("PUT", "/api/apps/{name}/owner-ceilings/{file}"): RouteAccess(
        "apps.owner_ceilings.write", UNSTABLE
    ),
    # The app's own token only; 403 for the host owner's dashboard session, an
    # internal caller and a Shared Crew teammate (apps/connection_call_routes.py,
    # apps/app_call_callers.py). Spends the Connection sign-in Crew holds.
    ("POST", "/api/apps/{name}/connections/{slug}/call"): RouteAccess(
        "apps.connection_calls.call", UNSTABLE
    ),
    # The app's own token only, and only an artifact that token's app created
    # (apps/own_artifacts_routes.py).
    ("DELETE", "/api/apps/{name}/artifacts/{slug}"): RouteAccess(
        "apps.artifacts.delete_own", UNSTABLE
    ),
    # Owner dashboard only: 403 for an app token and an internal caller
    # (apps/routes_import_plugin.py). Installs the converted plugin turned off.
    ("POST", "/api/apps/import-plugin"): RouteAccess("apps.import_plugin", UNSTABLE),
    # Owner dashboard only (apps/browser_recipes_routes.py); only narrows the approvals.
    ("POST", "/api/browser/recipe-watch-off"): RouteAccess(
        "apps.browser_recipes.watch_off", UNSTABLE
    ),
    # Internal secret plus an attested bot turn in its own thread
    # (handlers/member_memory_self.py); reads the bot's own memory, writes nothing.
    ("POST", "/api/member/self/memory/list"): RouteAccess("member.memory.list", UNSTABLE),
    # The Dashboard tab's Refresh bar (handlers/member_dashboard_refresh.py): the read
    # admits the owner or a relay teammate who reads the page; the press is the owner's.
    ("GET", "/api/members/{slug}/dashboard/refresh"): RouteAccess(
        "members.dashboard_refresh.read", UNSTABLE
    ),
    ("POST", "/api/members/{slug}/dashboard/refresh"): RouteAccess(
        "members.dashboard_refresh", UNSTABLE
    ),
    # The owner's yes to one of the page's summaries (the same handler module): the
    # host owner's alone, as turning a refresh script on in Schedule is.
    ("POST", "/api/members/{slug}/dashboard/summaries/on"): RouteAccess(
        "members.dashboard_summary_on", UNSTABLE
    ),
    # Owner only (require_owner_dashboard_request in handlers/members_soul.py): a Bot's
    # own Soul, read and written from the Bot editor's Soul section.
    ("GET", "/api/members/{slug}/soul"): RouteAccess("members.soul.read", UNSTABLE),
    ("PUT", "/api/members/{slug}/soul"): RouteAccess("members.soul.write", UNSTABLE),
    # Owner only, writes from the gateway's own machine only (handlers/bot_channels.py):
    # a Bot's chat app connections, behind the channel_servers preview.
    ("GET", "/api/members/{slug}/channels"): RouteAccess("members.channels.read", UNSTABLE),
    # Owner dashboard only, as the read above (handlers/bot_channel_list.py): the
    # public Slack channels a Bot's own Slack connection is in, from its server.
    ("GET", "/api/members/{slug}/channels/slack/joined"): RouteAccess(
        "members.channels.read", UNSTABLE
    ),
    ("POST", "/api/members/{slug}/channels/restart"): RouteAccess(
        "members.channels.write", UNSTABLE
    ),
    ("PUT", "/api/members/{slug}/channels/{kind}"): RouteAccess("members.channels.write", UNSTABLE),
    ("DELETE", "/api/members/{slug}/channels/{kind}"): RouteAccess(
        "members.channels.write", UNSTABLE
    ),
    # Memory owner gate (resolve_requested_memory_store in
    # handlers/memory_graph_layout_api.py). Each first refreshes the store's layout
    # file (StoreGraph.refresh: places new rows, and starts a background build when
    # the file is missing or stale), then answers from it.
    ("GET", "/api/memory/graph/overview"): RouteAccess("memory.graph.overview.refresh", UNSTABLE),
    ("GET", "/api/memory/graph/nodes"): RouteAccess("memory.graph.nodes.refresh", UNSTABLE),
    ("GET", "/api/memory/graph/search"): RouteAccess("memory.graph.search.refresh", UNSTABLE),
    ("POST", "/api/memory/graph/select"): RouteAccess("memory.graph.select.refresh", UNSTABLE),
    # Owner-only (require_owner_dashboard_request in handlers/memory_edit.py): the
    # record list of GET /api/memory/records, its parameters in a JSON body, for a
    # graph box select whose disc boxes outgrow a URL. Reads, writes nothing.
    ("POST", "/api/memory/records"): RouteAccess("memory.records.list", UNSTABLE),
    # The Kiro Memory source: the person's Kiro memories, owner only (handlers/memory_kiro.py).
    ("GET", "/api/memory/kiro"): RouteAccess("memory.kiro.list", UNSTABLE),
    ("GET", "/api/memory/kiro/sync"): RouteAccess("memory.kiro.sync.read", UNSTABLE),
    ("GET", "/api/memory/kiro/items/{id}"): RouteAccess("memory.kiro.item.read", UNSTABLE),
    # Owner dashboard only (handlers/memory_copy_jobs.py): a bot memory's copy jobs and
    # the copies one memory sent, read; start one, and undo its unchanged copies.
    # The gateway's scheduler copies and undoes to the end; no route does.
    ("GET", "/api/memory/copy-jobs"): RouteAccess("memory.copy_jobs.read", UNSTABLE),
    ("GET", "/api/memory/copy-jobs/outgoing"): RouteAccess(
        "memory.copy_jobs.outgoing.read", UNSTABLE
    ),
    ("POST", "/api/memory/copy-jobs/start"): RouteAccess("memory.copy_jobs.start", UNSTABLE),
    ("POST", "/api/memory/copy-jobs/undo"): RouteAccess("memory.copy_jobs.undo", UNSTABLE),
    # Owner dashboard only, lane-checked; removes only a failed launch that left
    # nothing behind (dashboard/handlers_cloud_launch_close.py).
    ("DELETE", "/api/cloud/launch/{id}"): RouteAccess("cloud.launch.delete", UNSTABLE),
    # Owner dashboard only, lane-checked, an app token refused; forgets an app's host
    # whose removal kept failing once its give-up time has passed
    # (dashboard/handlers_cloud_launch_close.py).
    ("POST", "/api/cloud/launch/{id}/forget"): RouteAccess("cloud.launch.forget", UNSTABLE),
    # Owner gate (handlers/connections_app_manifest.py); writes nothing.
    ("GET", "/api/connections/app-manifests"): RouteAccess(
        "connections.app_manifests.read", UNSTABLE
    ),
    # Owner dashboard only (handlers/connections_access_token.py); checks the token with
    # the provider, then writes the vault, mcp.json and the agent spec.
    ("POST", "/api/connections/{slug}/access-token"): RouteAccess(
        "connections.access_token.post", UNSTABLE
    ),
    ("DELETE", "/api/connections/{slug}/access-token"): RouteAccess(
        "connections.access_token.delete", UNSTABLE
    ),
    # Owner gate (handlers_instances_gate._guard); writes nothing.
    ("GET", "/api/instances/bots"): RouteAccess("instances.bots.read", UNSTABLE),
    # Internal secret plus the ledger fence (handlers/work_grant_mcp.py): adds MCP
    # servers to the worker an open item on the caller's own ledger is bound to.
    ("POST", "/api/work-ledger/grant-mcp"): RouteAccess("work_ledger.mcp_grant.change", UNSTABLE),
    # Owner gate (handlers_instances_gate._guard); mints a pane-relay capability
    # (instance_pane_relay), refused while instances.pane_relay is off and unless
    # the forward is up. RFC rfc-remote-crew-pane-relay, Phase 1a.
    ("POST", "/api/instances/{id}/pane-relay"): RouteAccess("instances.pane_relay.mint", UNSTABLE),
    # Same owner gate and setting as the mint; renews a LIVE capability, carrying
    # its original one-hour hard deadline forward so renewal cannot extend relay
    # authority past it. RFC rfc-remote-crew-pane-relay, Phase 1a.
    ("POST", "/api/instances/{id}/pane-relay/renew"): RouteAccess(
        "instances.pane_relay.mint", UNSTABLE
    ),
    # No hub credential; the capability in the path is the only proof (the auth
    # middleware exempts the exact "/instance-pane/" prefix). Relays to one
    # instance's forward; a capability that does not validate gets a plain 404.
    # RFC rfc-remote-crew-pane-relay, Phase 1a.
    ("*", "/instance-pane/{tail}"): RouteAccess("instances.pane_relay.serve", UNSTABLE),
    # One model-written document of a relayed pane, under a per-document
    # capability bound to that exact path (the same prefix exemption applies).
    ("GET", "/instance-doc/{tail}"): RouteAccess("instances.pane_relay.serve", UNSTABLE),
    # Internal secret plus session_status's caller gates (handlers/worker_capabilities.py);
    # reads the server names of the worker that caller would dispatch, writes nothing.
    ("GET", "/api/session-control/worker-capabilities"): RouteAccess(
        "session_control.worker_capabilities.read", UNSTABLE
    ),
    # Owner dashboard only (file_diff/handlers.py), refused for a remote chat's slot. The
    # summary starts or joins a diff computation and writes its cache entry; the pages
    # read that entry and write nothing.
    ("GET", "/api/file-diff/summary"): RouteAccess("file_diff.summary.compute", UNSTABLE),
    ("GET", "/api/file-diff/hunks"): RouteAccess("file_diff.hunks.read", UNSTABLE),
    ("GET", "/api/file-diff/lines"): RouteAccess("file_diff.lines.read", UNSTABLE),
    ("GET", "/api/file-diff/blob"): RouteAccess("file_diff.blob.read", UNSTABLE),
    # Owner dashboard only (handlers/optimizer.py); the built-in prompt text, writes nothing.
    ("GET", "/api/optimizer/instructions"): RouteAccess("optimizer.instructions.read", UNSTABLE),
    # Owner dashboard only (handlers/mcp_project_file.py); adds one server to a chat
    # folder's project MCP file, the Apply of an mcp.server card with target project.
    ("POST", "/api/mcp/project-file"): RouteAccess("mcp.project_file.change", UNSTABLE),
    # Owner dashboard only (chat_api/slot_effort.py); restarts the slot's idle session.
    ("POST", "/api/chat/slots/{slot}/approve-for-me"): RouteAccess(
        "chat.approve_for_me.change", UNSTABLE
    ),
    # Dashboard or app owning the slot (chat_api/slot_effort.py); moves the live claude
    # session out of Claude's auto mode, never into it.
    ("POST", "/api/chat/slots/{slot}/auto-mode"): RouteAccess("chat.auto_mode.leave", UNSTABLE),
    # The owner gate, which a Shared Crew teammate passes too; 403 for an app token and an
    # internal caller (handlers/chat_workflow_launch.py). Sets the chat's Use workflows
    # value on its live Kiro Agent session, or keeps it for the chat's first session, and
    # once the value holds saves it as the value new chats start on.
    ("POST", "/api/chat/slots/{slot}/workflow-launch"): RouteAccess(
        "chat.workflow_launch.change", UNSTABLE
    ),
    # Loopback or same-user socket plus X-Local-Secret (handlers/core.py); revokes one
    # link's credential family for `kirocrew logout --link`.
    ("POST", "/api/logout/link"): RouteAccess("auth.logout_link.revoke", UNSTABLE),
    # The owner dashboard, or the slot's owner app through the slot-ownership checkpoint
    # (handlers/background_tasks.py); the list writes nothing, cancel, cancel-all and
    # move ask the chat's engine, and the output read is a redacted, rate-capped proxy.
    ("GET", "/api/chat/slots/{slot}/background-tasks"): RouteAccess(
        "chat.background_tasks.list", UNSTABLE
    ),
    ("POST", "/api/chat/slots/{slot}/background-tasks/move"): RouteAccess(
        "chat.background_tasks.move", UNSTABLE
    ),
    ("POST", "/api/chat/slots/{slot}/background-tasks/cancel-all"): RouteAccess(
        "chat.background_tasks.cancel_all", UNSTABLE
    ),
    ("POST", "/api/chat/slots/{slot}/background-tasks/{task_id}/cancel"): RouteAccess(
        "chat.background_tasks.cancel", UNSTABLE
    ),
    ("GET", "/api/chat/slots/{slot}/background-tasks/{task_id}/output"): RouteAccess(
        "chat.background_tasks.output", UNSTABLE
    ),
    # A cron run's and a sub-agent run's jobs (handlers/run_background_jobs.py): behind
    # the gates of the run's own stop (``POST /api/crons/{id}/cancel``,
    # ``DELETE /api/spawn/{id}``); the list writes nothing, a stop asks the engine.
    ("GET", "/api/crons/{job_id}/background-jobs"): RouteAccess(
        "crons.background_jobs.list", UNSTABLE
    ),
    ("POST", "/api/crons/{job_id}/background-jobs/{task_id}/stop"): RouteAccess(
        "crons.background_jobs.stop", UNSTABLE
    ),
    ("GET", "/api/spawn/{agent_id}/background-jobs"): RouteAccess(
        "spawn.background_jobs.list", UNSTABLE
    ),
    ("POST", "/api/spawn/{agent_id}/background-jobs/{task_id}/stop"): RouteAccess(
        "spawn.background_jobs.stop", UNSTABLE
    ),
    # The DELETE close's gates but not its close-only checks (chat_api/conductor_close.py);
    # writes nothing, an app caller gets 0.
    ("GET", "/api/chat/slots/{slot}/close-preview"): RouteAccess(
        "chat.close_preview.read", UNSTABLE
    ),
    # Dashboard user only (chat_folders._toggle_slot_user_flag): 403 for an app token
    # and an internal caller.
    ("PATCH", "/api/chat/slots/{slot}/source-links-off"): RouteAccess(
        "chat.source_links_off.change", UNSTABLE
    ),
    # Machine owner only (shared_crew/routes_admission.api_slot_start_now): 403 for a
    # teammate, an app token and an internal caller.
    ("POST", "/api/chat/slots/{slot}/start-now"): RouteAccess("shared_crew.start_now", UNSTABLE),
    # Dashboard user only, past the slot-ownership checkpoint: 403 for an app token
    # and an internal caller (handlers/pinned_memory_panel.py); writes nothing.
    ("GET", "/api/chat/slots/{slot}/pinned-memory"): RouteAccess(
        "chat.pinned_memory.read", UNSTABLE
    ),
    # Dashboard user, or the slot's owner app through the slot-ownership checkpoint
    # (chat_history_search.py); bounded transcript reads, writes nothing.
    ("GET", "/api/chat/slots/{slot}/history/search"): RouteAccess(
        "chat.history_search.read", UNSTABLE
    ),
    ("GET", "/api/chat/slots/{slot}/history/around"): RouteAccess(
        "chat.history_around.read", UNSTABLE
    ),
    ("GET", "/api/chat/slots/{slot}/history/counts"): RouteAccess(
        "chat.history_counts.read", UNSTABLE
    ),
    ("GET", "/api/chat/slots/{slot}/history/prompts"): RouteAccess(
        "chat.history_prompts.read", UNSTABLE
    ),
    # The same gate, for one page of the same transcript (decision_card_face.py).
    ("GET", "/api/chat/slots/{slot}/answered-card/{card_id}/page"): RouteAccess(
        "chat.answered_card_page.read", UNSTABLE
    ),
    ("GET", "/api/chat/slots/{slot}/card-picture/{name}"): RouteAccess(
        "chat.card_picture.read", UNSTABLE
    ),
    # Owner gate, then the machine owner alone (crew_api_grant_requests). The Crew API
    # RFC marks the Owner tier experimental. Contract test: test_crew_api_grant_requests.py.
    ("GET", "/v1/crew/owner/grants"): RouteAccess("crew_api.grants.list", PREVIEW),
    # Owner gate, then the machine owner alone (crew_api_entry_grants): make an entry
    # grant and answer its secret once. Contract test: test_crew_api_entry_grants.py.
    ("POST", "/v1/crew/owner/grants"): RouteAccess("crew_api.grants.create", PREVIEW),
    # Owner gate, then the machine owner alone (crew_api_grant_changes): pause a grant or
    # remove its Bots, and resume it. Contract test: test_crew_api_grant_pause_routes.py.
    ("PATCH", "/v1/crew/owner/grants/{grant_id}"): RouteAccess("crew_api.grants.update", PREVIEW),
    ("POST", "/v1/crew/owner/grants/{grant_id}/resume"): RouteAccess(
        "crew_api.grants.resume", PREVIEW
    ),
    # Owner gate, then the machine owner alone on this machine (crew_api_entry_grants): a new
    # secret for an owner_remote grant. Contract test: test_crew_api_owner_remote.py.
    ("POST", "/v1/crew/owner/grants/{grant_id}/renew"): RouteAccess(
        "crew_api.grants.renew", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_owner_artifacts): the twins of
    # GET /api/artifacts, GET /api/artifacts/{slug}/versions and
    # GET /api/artifacts/{slug}/comments, same handlers.
    # Contract test: test_crew_api_owner_artifacts.py.
    ("GET", "/v1/crew/owner/artifacts"): RouteAccess("crew_api.owner_artifacts.list", PREVIEW),
    ("GET", "/v1/crew/owner/artifacts/{artifact_id}/versions"): RouteAccess(
        "crew_api.owner_artifacts.versions.list", PREVIEW
    ),
    ("GET", "/v1/crew/owner/artifacts/{artifact_id}/comments"): RouteAccess(
        "crew_api.owner_artifacts.comments.list", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_owner_cards): the twin of
    # GET /api/cards/pending, same handler, and the owner's answer to one change card.
    # Contract test: test_crew_api_owner_cards.py.
    ("GET", "/v1/crew/owner/cards"): RouteAccess("crew_api.owner_cards.list", PREVIEW),
    ("POST", "/v1/crew/owner/cards/{card_id}/decision"): RouteAccess(
        "crew_api.owner_cards.decide", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_questions): the questions the
    # owner's chats wait on, and the owner's answer to one.
    # Contract test: test_crew_api_questions.py.
    ("GET", "/v1/crew/owner/questions"): RouteAccess("crew_api.questions.list", PREVIEW),
    ("GET", "/v1/crew/owner/questions/{question_id}"): RouteAccess(
        "crew_api.questions.read", PREVIEW
    ),
    ("POST", "/v1/crew/owner/questions/{question_id}/answer"): RouteAccess(
        "crew_api.questions.answer", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_decision_cards): the cards the
    # owner's Bots ask with, and the owner's answer to one, sent as POST /api/chat sends it.
    # Contract test: test_crew_api_decision_cards.py.
    ("GET", "/v1/crew/owner/decision-cards"): RouteAccess("crew_api.decision_cards.list", PREVIEW),
    ("GET", "/v1/crew/owner/decision-cards/{card_id}"): RouteAccess(
        "crew_api.decision_cards.read", PREVIEW
    ),
    ("GET", "/v1/crew/owner/decision-cards/{card_id}/pictures/{name}"): RouteAccess(
        "crew_api.decision_cards.picture", PREVIEW
    ),
    ("POST", "/v1/crew/owner/decision-cards/{card_id}/answer"): RouteAccess(
        "crew_api.decision_cards.answer", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_owner_settings): a closed list of
    # gateway-wide settings, checked and saved as PATCH /api/config/kirocrew does.
    # Contract test: test_crew_api_owner_settings.py.
    ("GET", "/v1/crew/owner/settings"): RouteAccess("crew_api.owner_settings.read", PREVIEW),
    ("PATCH", "/v1/crew/owner/settings"): RouteAccess("crew_api.owner_settings.update", PREVIEW),
    # Owner gate, then the machine owner alone (crew_api_owner_bot_config): the twins of
    # the Bot profile's /api/members and /api/agents routes, same handlers. The Crew API
    # RFC marks the Owner tier experimental.
    # Contract test: test_crew_api_owner_bot_config.py; PUT (crew_api_owner_bot_register,
    # the twin of POST /api/agents): test_crew_api_owner_bot_register.py.
    # Not `.read`: the roster it reads may record a Bot's config drift (reconcile_member_config).
    ("GET", "/v1/crew/owner/bots/{slug}"): RouteAccess("crew_api.owner_bots.resolve", PREVIEW),
    ("PUT", "/v1/crew/owner/bots/{slug}"): RouteAccess("crew_api.owner_bots.register", PREVIEW),
    ("PATCH", "/v1/crew/owner/bots/{slug}"): RouteAccess("crew_api.owner_bots.update", PREVIEW),
    ("DELETE", "/v1/crew/owner/bots/{slug}"): RouteAccess("crew_api.owner_bots.delete", PREVIEW),
    ("POST", "/v1/crew/owner/bots/{slug}/avatar"): RouteAccess(
        "crew_api.owner_bots.avatar", PREVIEW
    ),
    # Owner gate, then the machine owner alone: starts a turn in the Bot's own chat, the body
    # a ref alone (crew_api_owner_bot_wake). Contract test: test_crew_api_owner_bot_wake.py.
    ("POST", "/v1/crew/owner/bots/{slug}/wake"): RouteAccess("crew_api.owner_bots.wake", PREVIEW),
    # Owner gate, then the machine owner alone: whether the Bot's own chat moves
    # (crew_api_owner_bot_health).
    # Contract test: test_crew_api_owner_bot_health.py.
    ("GET", "/v1/crew/owner/bots/{slug}/health"): RouteAccess(
        "crew_api.owner_bots.health", PREVIEW
    ),
    # Owner gate, then the machine owner alone: Stop, then Reload session, on the Bot's
    # own chat (crew_api_owner_bot_restart).
    # Contract test: test_crew_api_owner_bot_restart.py.
    ("POST", "/v1/crew/owner/bots/{slug}/restart"): RouteAccess(
        "crew_api.owner_bots.restart", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_owner_bot_mcp): one Bot's own MCP
    # servers. Contract test: test_crew_api_owner_bot_mcp.py and ..._write.py.
    ("GET", "/v1/crew/owner/bots/{slug}/mcp-servers"): RouteAccess(
        "crew_api.owner_bots.mcp_servers.list", PREVIEW
    ),
    ("GET", "/v1/crew/owner/bots/{slug}/mcp-servers/{server}"): RouteAccess(
        "crew_api.owner_bots.mcp_servers.read", PREVIEW
    ),
    ("POST", "/v1/crew/owner/bots/{slug}/mcp-servers"): RouteAccess(
        "crew_api.owner_bots.mcp_servers.create", PREVIEW
    ),
    ("PATCH", "/v1/crew/owner/bots/{slug}/mcp-servers/{server}"): RouteAccess(
        "crew_api.owner_bots.mcp_servers.update", PREVIEW
    ),
    ("DELETE", "/v1/crew/owner/bots/{slug}/mcp-servers/{server}"): RouteAccess(
        "crew_api.owner_bots.mcp_servers.delete", PREVIEW
    ),
    # Owner gate, then the machine owner alone (crew_api_owner_goals): the twins of the
    # Goals tab's /api/members/{slug}/goals routes, same handlers.
    # Contract test: test_crew_api_owner_goals.py.
    ("GET", "/v1/crew/owner/bots/{slug}/goals"): RouteAccess(
        "crew_api.owner_bots.goals.read", PREVIEW
    ),
    ("PUT", "/v1/crew/owner/bots/{slug}/goals/long-term"): RouteAccess(
        "crew_api.owner_bots.goals.write", PREVIEW
    ),
    ("DELETE", "/v1/crew/owner/bots/{slug}/goals/items/{goal_id}"): RouteAccess(
        "crew_api.owner_bots.goals.remove", PREVIEW
    ),
    ("POST", "/v1/crew/owner/bots/{slug}/goals/items/{goal_id}/restore"): RouteAccess(
        "crew_api.owner_bots.goals.restore", PREVIEW
    ),
    ("PUT", "/v1/crew/owner/bots/{slug}/goals/key-results"): RouteAccess(
        "crew_api.owner_bots.key_results.write", PREVIEW
    ),
    ("DELETE", "/v1/crew/owner/bots/{slug}/goals/key-results/{kr_id}"): RouteAccess(
        "crew_api.owner_bots.key_results.remove", PREVIEW
    ),
    ("POST", "/v1/crew/owner/bots/{slug}/goals/key-results/{kr_id}/restore"): RouteAccess(
        "crew_api.owner_bots.key_results.restore", PREVIEW
    ),
    # Managed-environment lane (managed_env/routes.py): owner dashboard, 403 for a
    # teammate (teammate_access), 404 while the crew_client preview is off. The list
    # calls the service's List on every read, so it is not a `.read`.
    ("GET", "/api/managed-environments/list"): RouteAccess("managed_environments.list", UNSTABLE),
    ("GET", "/api/managed-environments/ssh-config"): RouteAccess(
        "managed_environments.ssh_config.read", UNSTABLE
    ),
    ("POST", "/api/managed-environments/ssh-config"): RouteAccess(
        "managed_environments.ssh_config.write", UNSTABLE
    ),
    ("POST", "/api/managed-environments/{sandbox_id}/ssh-session"): RouteAccess(
        "managed_environments.ssh_session.start", UNSTABLE
    ),
    # Add one environment another client made, after a fresh List for this sign-in shows it.
    ("POST", "/api/managed-environments/{sandbox_id}/adopt"): RouteAccess(
        "managed_environments.adopt", UNSTABLE
    ),
    # Stop or resume one environment this Crew made or the person added; delete one it made.
    ("POST", "/api/managed-environments/{sandbox_id}/{action}"): RouteAccess(
        "managed_environments.change", UNSTABLE
    ),
    # Owner gate on every verb (handlers/ssh_auth_sock_consent.py), verbs from its audit
    # operation names; the GET writes nothing but a refused caller's audit row.
    ("GET", "/api/ssh-agent/consent"): RouteAccess("ssh_agent.consent.read", UNSTABLE),
    ("POST", "/api/ssh-agent/consent"): RouteAccess("ssh_agent.consent.grant", UNSTABLE),
    ("DELETE", "/api/ssh-agent/consent"): RouteAccess("ssh_agent.consent.revoke", UNSTABLE),
    # Dashboard caller reads a bounded overlap report across pending and live skills;
    # nothing is staged, approved or dismissed (handlers/skills_audit.py).
    ("GET", "/api/skills/-/audit"): RouteAccess("skills.audit.read", UNSTABLE),
    # Gateway auth middleware; lists the shipped skills the user deleted, writes nothing
    # (handlers/prompts_skill_edits.py api_skills_uninstalled).
    ("GET", "/api/skills/-/uninstalled"): RouteAccess("skills.uninstalled.read", UNSTABLE),
    # Owner gate (_deny_non_owner_skill_operation), under the skill write lock; reinstalls
    # one deleted shipped skill, audited as skill_restore_builtin.
    ("POST", "/api/skills/-/restore-builtin"): RouteAccess("skills.restore_builtin", UNSTABLE),
    # Owner dashboard only (handlers/tailnet_mobile.py _guard); removes only the listed
    # phone-access keys from config.local.json.
    ("POST", "/api/tailnet/mobile/clear-overrides"): RouteAccess(
        "tailnet.mobile.clear_overrides", UNSTABLE
    ),
    # The work ledger's gate (handlers/work_ledger.py): the caller's own ledger only.
    # Creates every item of a batch, then starts their sessions after the reply.
    ("POST", "/api/work-ledger/dispatch"): RouteAccess("work_ledger.dispatch", UNSTABLE),
    # Strict internal path (/api/agent-ask), plus each entry's own signed session token
    # checked against the card's owner (handlers/agent_ask_watch.py). It marks the
    # named cards polled, so it is not a `.read`.
    ("POST", "/api/agent-ask/watch"): RouteAccess("agent_ask.watch", UNSTABLE),
    # Gateway auth middleware: 403 without a token (tips.api_tips_exploratory); reads only.
    ("GET", "/api/tips/exploratory"): RouteAccess("tips.exploratory.read", UNSTABLE),
    # Gateway auth middleware, then for a dashboard session the owner or a Shared Crew
    # teammate; an app token or internal caller passes, as on the artifact detail route
    # (artifacts_parts/library_reads.py). Builds a Word file from one artifact's shown
    # text, writes nothing.
    ("GET", "/api/artifacts/{slug}/docx"): RouteAccess("artifacts.export_docx", UNSTABLE),
    # Owner dashboard or Shared Crew teammate only: 404 for an app token, 403 for an
    # internal caller (dashboard/handlers/member_held_limits.py).
    ("GET", "/api/members/{slug}/held-limits"): RouteAccess("members.held_limits.read", UNSTABLE),
    # The goals GET's gate: owner or Shared Crew teammate, an app token refused
    # (dashboard/handlers/member_usage.py); reads the usage rows, writes nothing.
    ("GET", "/api/members/{slug}/usage"): RouteAccess("members.goals.usage", UNSTABLE),
    # Same callers as the read; ends every held limit the page showed.
    ("POST", "/api/members/{slug}/held-limits/release"): RouteAccess(
        "members.held_limits.release", UNSTABLE
    ),
    # Owner dashboard only (handlers/workflows.py): 403 for an app token and an internal
    # caller; reads one step's in-memory transcript, writes nothing.
    ("GET", "/api/workflows/runs/{run_id}/agents/{agent_id}/transcript"): RouteAccess(
        "workflows.step_transcript.read", UNSTABLE
    ),
    # No check of its own (handlers/workflows.py): any caller the gateway auth
    # middleware admits, the internal secret included. Reads config.json, writes nothing.
    ("GET", "/api/workflows/engine"): RouteAccess("workflows.engine.read", UNSTABLE),
    # Owner dashboard only (handlers/workflows.py ``api_workflow_definition_apps``): the
    # owner allows Crew API apps to run a saved workflow's current revision, or stops it.
    ("PUT", "/api/workflows/definitions/{workflow_ref}/apps"): RouteAccess(
        "workflows.definition_apps.set", UNSTABLE
    ),
    # Kiro Workflows on Kiro Agent (handlers/kas_workflows.py ``_refusal``). The owner gate,
    # which a Shared Crew teammate passes too; 403 for an app token and an internal
    # caller. 409 ``engine_not_kas`` unless Kiro Agent is the backend and
    # ``agent.kas_workflows`` is on; with the switch off and a run still held, the state,
    # run, runs, chat runs and step transcript reads and a run's cancel stay open.
    #
    # Each asks Kiro Agent for the project's recipes on a live process, starting the
    # gateway's query process when none is up; the detail also reads the listed
    # ``.workflow.json`` file. Neither writes anything.
    ("GET", "/api/workflows/kas/recipes"): RouteAccess("workflows.kas.recipes.list", UNSTABLE),
    ("GET", "/api/workflows/kas/recipes/detail"): RouteAccess(
        "workflows.kas.recipe_detail.fetch", UNSTABLE
    ),
    # Writes a new recipe file under the project's or the user's workflows folder,
    # never over an existing one.
    ("POST", "/api/workflows/kas/recipes"): RouteAccess("workflows.kas.recipes.create", UNSTABLE),
    # Removes one recipe file Kiro Agent lists for the project and does not mark read-only.
    ("DELETE", "/api/workflows/kas/recipes"): RouteAccess("workflows.kas.recipes.delete", UNSTABLE),
    # The router's memory only: starts no process, sends nothing, writes nothing.
    ("GET", "/api/workflows/kas/state"): RouteAccess("workflows.kas.state.read", UNSTABLE),
    ("GET", "/api/workflows/kas/runs/{workflow_id}"): RouteAccess(
        "workflows.kas.run.read", UNSTABLE
    ),
    # Each asks Kiro Agent for runs (starting the query process when none is up) and
    # updates the gateway's copy of them; the project list also drops a run deleted
    # elsewhere together with its held requests, and the chat list inspects the runs it
    # has no step tree for.
    ("GET", "/api/workflows/kas/runs"): RouteAccess("workflows.kas.runs.list", UNSTABLE),
    ("GET", "/api/workflows/kas/slots/{slot}/runs"): RouteAccess(
        "workflows.kas.chat_runs.list", UNSTABLE
    ),
    # Starts the run at once on the parent chat's live Kiro Agent session.
    ("POST", "/api/workflows/kas/runs"): RouteAccess("workflows.kas.runs.start", UNSTABLE),
    # ``.resolve``: a step this gateway has not seen is inspected and its history
    # replayed once with ``session/load``, which brings back the step's open permission
    # requests for the router to hold or decide.
    ("GET", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/transcript"): RouteAccess(
        "workflows.kas.step_transcript.resolve", UNSTABLE
    ),
    # Run and step controls, each sent to the Kiro Agent process that drives the run:
    # pause, resume, cancel or delete a run; retry its failed steps or run it again;
    # reply to a parked step, change its model, give an exhausted loop more passes, end
    # a paused step as done or failed, or stop one running step.
    ("POST", "/api/workflows/kas/runs/{workflow_id}/{action}"): RouteAccess(
        "workflows.kas.run.control", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/retry"): RouteAccess(
        "workflows.kas.run.retry", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/restart"): RouteAccess(
        "workflows.kas.run.restart", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/reply"): RouteAccess(
        "workflows.kas.step.reply", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/model"): RouteAccess(
        "workflows.kas.step_model.change", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/grant"): RouteAccess(
        "workflows.kas.step.grant", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/complete"): RouteAccess(
        "workflows.kas.step.complete", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/runs/{workflow_id}/steps/{node_id}/cancel"): RouteAccess(
        "workflows.kas.step.cancel", UNSTABLE
    ),
    # Answer a held approval (a step's permission request or a plan) with one of its
    # options, or a step's question (or dismiss the question).
    ("POST", "/api/workflows/kas/approvals/{key}"): RouteAccess(
        "workflows.kas.approval.answer", UNSTABLE
    ),
    ("POST", "/api/workflows/kas/questions/{key}"): RouteAccess(
        "workflows.kas.question.answer", UNSTABLE
    ),
    # Sends the chat its reconnect turn now and resets its automatic reconnect tries.
    ("POST", "/api/workflows/kas/slots/{slot}/reconnect"): RouteAccess(
        "workflows.kas.chat.reconnect", UNSTABLE
    ),
    # Owner dashboard or internal caller (artifacts_parts/canvas_assets.py); a restricted
    # session is refused. Writes one picture into a store-owned canvas's assets folder.
    ("POST", "/api/artifacts/{slug}/assets"): RouteAccess(
        "artifacts.canvas_asset.upload", UNSTABLE
    ),
    # Gateway auth middleware, then for a dashboard session the owner or a Shared Crew
    # teammate; an app token or internal caller passes (artifacts_parts/canvas_assets.py).
    # Reads one stored picture of a canvas.
    ("GET", "/api/artifacts/{slug}/assets/{name}"): RouteAccess(
        "artifacts.canvas_asset.read", UNSTABLE
    ),
    # The owner or a Shared Crew teammate (dashboard/short_list.py); an app token and every
    # internal-auth caller get 404. Every open session as a short row.
    ("GET", "/api/chat/short-list"): RouteAccess("chat.short_list.read", UNSTABLE),
    # Machine owner only (dashboard/handlers/bots_missing.py); 403 for anyone else, a
    # request the instance pane relays included. Putting back also brings back old keys.
    ("GET", "/api/security/bots-missing"): RouteAccess("security.bots_missing.read", UNSTABLE),
    ("POST", "/api/security/bots-missing/put-back"): RouteAccess(
        "security.bots_missing.put_back", UNSTABLE
    ),
    ("POST", "/api/security/bots-missing/undo"): RouteAccess(
        "security.bots_missing.undo", UNSTABLE
    ),
    ("POST", "/api/security/bots-missing/keep"): RouteAccess(
        "security.bots_missing.keep", UNSTABLE
    ),
    # Machine owner only (dashboard/handlers/yolo_ack.py); 403 for anyone else.
    ("GET", "/api/chat/yolo-ack"): RouteAccess("chat.yolo_ack.read", UNSTABLE),
    # Machine owner only; writes the owner's yolo_ack.json record.
    ("PUT", "/api/chat/yolo-ack"): RouteAccess("chat.yolo_ack.set", UNSTABLE),
    # The owner or a Shared Crew teammate (dashboard/handlers/yolo_off.py); an app token
    # and every internal-auth caller get 403. Ends YOLO for every session.
    ("POST", "/api/chat/yolo-off"): RouteAccess("chat.yolo.turn_off", UNSTABLE),
    # Machine owner only (dashboard/mode_scope.py); 403 for anyone else.
    # Sets the All chats mode and applies it to every open chat, own picks included;
    # "off" changes only the new-chat default.
    ("POST", "/api/chat/all-chats-mode"): RouteAccess("chat.all_chats_mode.set", UNSTABLE),
    # Machine owner only; moves YOLO to off, the whole gateway or per chat.
    ("POST", "/api/chat/yolo-scope"): RouteAccess("chat.yolo_scope.set", UNSTABLE),
    # Machine owner only; closes the one-time banner of an old YOLO moved to Trust.
    ("POST", "/api/chat/yolo-migration-notice/dismiss"): RouteAccess(
        "chat.yolo_migration_notice.dismiss", UNSTABLE
    ),
    # Owner dashboard only (dashboard/handlers/title_prompt.py); built-in prompt text,
    # reads no conversation and writes nothing.
    ("GET", "/api/chat/title-prompt"): RouteAccess("chat.title_prompt.read", UNSTABLE),
    # Internal callers only (server_internal_paths); 403 for a session a Slack shared
    # user drives (dashboard/shared_turn.py). Reads and writes nothing.
    ("POST", "/api/sessions/history-access"): RouteAccess(
        "sessions.history_access.check", UNSTABLE
    ),
    # Owner gate (crew_api_owner.owner_route); Crew API phase 1a, no preview marking.
    # Contract test: test_crew_api_models.py.
    ("GET", "/v1/models"): RouteAccess("crew_api.models.list", STABLE),
    # Any dashboard caller (handlers/updates_check.py): the machine owner's click runs
    # the manual check; every other caller is answered as GET is.
    ("POST", "/api/update/check"): RouteAccess("updates.check", UNSTABLE),
    # Owner gate (handlers/updates_apply.py api_gateway_restart_census); reads what a
    # restart now would cut, restarts nothing. The name is the owner gate's own.
    ("GET", "/api/restart"): RouteAccess("update.restart_census.read", UNSTABLE),
    # Owner dashboard only (handlers/telemetry_onboarding_step.py): counts one
    # finished first-run step; reads two closed names and stores nothing.
    ("POST", "/api/telemetry/onboarding-step"): RouteAccess(
        "telemetry.onboarding_step.record", UNSTABLE
    ),
    # Dashboard callers only; an app is refused, SEL-audited
    # (handlers/telemetry_chat_spend.py). Reads one chat's per-turn usage rows.
    ("GET", "/api/usage/chat-spend"): RouteAccess("usage.chat_spend.read", UNSTABLE),
    # Owner gate, then the machine owner; or a verified app credential with a Bot of
    # its grant (crew_api_responses, crew_api_grant_turn).
    # Contract tests: test_crew_api_responses.py, test_crew_api_grant_turn.py.
    ("POST", "/v1/responses"): RouteAccess("crew_api.responses.create", PREVIEW),
    # The same two checks (crew_api_response_reads): a turn is read back by its owner.
    # Contract test: test_crew_api_response_reads.py.
    # ``.resolve``: a read removes an expired record and moves a damaged file aside.
    ("GET", "/v1/responses/{response_id}"): RouteAccess("crew_api.responses.resolve", PREVIEW),
    ("GET", "/v1/responses/{response_id}/input_items"): RouteAccess(
        "crew_api.responses.input_items.resolve", PREVIEW
    ),
    # The same two checks (crew_api_response_cancel): a turn is stopped by its owner.
    # Contract test: test_crew_api_response_cancel.py.
    ("POST", "/v1/responses/{response_id}/cancel"): RouteAccess(
        "crew_api.responses.cancel", PREVIEW
    ),
    # The same two checks (crew_api_conversations): a conversation is its owner's.
    # Contract test: test_crew_api_conversations.py.
    ("POST", "/v1/conversations"): RouteAccess("crew_api.conversations.create", PREVIEW),
    ("GET", "/v1/conversations/{conversation_id}"): RouteAccess(
        "crew_api.conversations.resolve", PREVIEW
    ),
    ("POST", "/v1/conversations/{conversation_id}"): RouteAccess(
        "crew_api.conversations.update", PREVIEW
    ),
    ("DELETE", "/v1/conversations/{conversation_id}"): RouteAccess(
        "crew_api.conversations.delete", PREVIEW
    ),
    # The two paged reads (crew_api_conversation_lists), behind the same two checks.
    # Contract test: test_crew_api_conversation_routes.py.
    ("GET", "/v1/conversations"): RouteAccess("crew_api.conversations.list.resolve", PREVIEW),
    ("GET", "/v1/conversations/{conversation_id}/items"): RouteAccess(
        "crew_api.conversations.items.resolve", PREVIEW
    ),
    # One conversation's event stream (crew_api_events), behind the same two checks.
    # Contract test: test_crew_api_events.py.
    ("GET", "/v1/crew/events"): RouteAccess("crew_api.events.resolve", PREVIEW),
    # The approvals of Crew API conversations, read only (crew_api_public_approvals),
    # behind the same two checks. Contract test: test_crew_api_public_approvals.py.
    ("GET", "/v1/crew/approvals"): RouteAccess("crew_api.public_approvals.list.resolve", PREVIEW),
    ("GET", "/v1/crew/approvals/{approval_id}"): RouteAccess(
        "crew_api.public_approvals.resolve", PREVIEW
    ),
    # The embed credential's answer to an approval of its own conversation, and the
    # embed page that holds the credential (crew_api_embed, crew_api_embed_decision).
    # Direct local requests only; the two sign-in POSTs need the host owner's dashboard
    # sign-in. Contract test: test_crew_api_embed.py.
    ("POST", "/v1/crew/approvals/{approval_id}/decision"): RouteAccess(
        "crew_api.approvals.embed_decide", PREVIEW
    ),
    ("GET", "/embed"): RouteAccess("crew_api.embed.page", PREVIEW),
    ("GET", "/embed/embed.js"): RouteAccess("crew_api.embed.asset", PREVIEW),
    ("GET", "/embed/sign-in.js"): RouteAccess("crew_api.embed.asset", PREVIEW),
    ("GET", "/embed/confirm.js"): RouteAccess("crew_api.embed.asset", PREVIEW),
    ("GET", "/embed/confirm"): RouteAccess("crew_api.embed.confirm_page", PREVIEW),
    ("GET", "/embed/embed.css"): RouteAccess("crew_api.embed.asset", PREVIEW),
    ("GET", "/embed/sign-in"): RouteAccess("crew_api.embed.sign_in_page", PREVIEW),
    ("POST", "/embed/sign-in"): RouteAccess("crew_api.embed.sign_in", PREVIEW),
    ("POST", "/embed/session"): RouteAccess("crew_api.embed.session", PREVIEW),
    ("GET", "/embed/approval"): RouteAccess("crew_api.embed.approval.resolve", PREVIEW),
    # A verified app credential that holds the route's artifacts scope, or the owner
    # gate and then the machine owner alone (crew_api_artifacts). An app sees only what
    # its own grant created. The read is ``.resolve``: ``ArtifactStore.get`` can write
    # to the artifact's record. Contract test: test_crew_api_artifacts.py.
    ("POST", "/v1/crew/artifacts"): RouteAccess("crew_api.artifacts.create", PREVIEW),
    ("GET", "/v1/crew/artifacts"): RouteAccess("crew_api.artifacts.list", PREVIEW),
    ("GET", "/v1/crew/artifacts/{artifact_id}"): RouteAccess("crew_api.artifacts.resolve", PREVIEW),
    # The same two checks (crew_api_artifact_changes). Contract test:
    # test_crew_api_artifact_changes.py.
    ("PATCH", "/v1/crew/artifacts/{artifact_id}"): RouteAccess(
        "crew_api.artifacts.update", PREVIEW
    ),
    ("DELETE", "/v1/crew/artifacts/{artifact_id}"): RouteAccess(
        "crew_api.artifacts.delete", PREVIEW
    ),
    ("GET", "/v1/crew/artifacts/{artifact_id}/versions"): RouteAccess(
        "crew_api.artifacts.versions.list", PREVIEW
    ),
    # The same two checks (crew_api_artifact_comments). Contract test:
    # test_crew_api_artifact_comments.py.
    ("GET", "/v1/crew/artifacts/{artifact_id}/comments"): RouteAccess(
        "crew_api.artifacts.comments.list", PREVIEW
    ),
    ("POST", "/v1/crew/artifacts/{artifact_id}/comments"): RouteAccess(
        "crew_api.artifacts.comments.create", PREVIEW
    ),
    # An installed App's credential that holds github:run and github.run, and nothing
    # else; a first-party session is 404 (crew_api_github_commands). Contract test:
    # test_crew_api_github_commands.py.
    ("POST", "/v1/crew/github/commands/{command_id}"): RouteAccess(
        "crew_api.github.commands.run", PREVIEW
    ),
    # The machine owner, and an app credential that holds knowledge.read and
    # knowledge:read (crew_api_scopes judges it). Contract test:
    # test_crew_api_knowledge.py.
    ("POST", "/v1/crew/knowledge/search"): RouteAccess("crew_api.knowledge.search", PREVIEW),
    # The machine owner, and an app credential that holds memory.read, memory.global,
    # memory:read and the grant's Global memory switch (crew_api_scopes judges the
    # first three, crew_api_memory the switch). Contract test: test_crew_api_memory.py.
    ("POST", "/v1/crew/memory/recall"): RouteAccess("crew_api.memory.recall", PREVIEW),
    # The machine owner, and an app credential that holds notifications.send and
    # notifications:send (crew_api_scopes judges it). Contract test:
    # test_crew_api_notifications.py.
    ("POST", "/v1/crew/notifications"): RouteAccess("crew_api.notifications.send", PREVIEW),
    # Webhook connections (crew_api_inbound_webhooks): the owner gate and then the machine
    # owner alone; no app. Create and rotate answer the token once.
    # Contract test: test_crew_api_inbound_webhooks.py.
    ("GET", "/v1/crew/inbound-webhooks"): RouteAccess("crew_api.inbound_webhooks.list", PREVIEW),
    ("POST", "/v1/crew/inbound-webhooks"): RouteAccess("crew_api.inbound_webhooks.create", PREVIEW),
    ("DELETE", "/v1/crew/inbound-webhooks/{webhook_id}"): RouteAccess(
        "crew_api.inbound_webhooks.delete", PREVIEW
    ),
    ("POST", "/v1/crew/inbound-webhooks/{webhook_id}/rotate"): RouteAccess(
        "crew_api.inbound_webhooks.rotate", PREVIEW
    ),
    # The machine owner, and an app credential that holds responses:write
    # (crew_api_scopes judges it); each caller deletes only its own files. Contract
    # test: test_crew_api_files.py.
    ("POST", "/v1/files"): RouteAccess("crew_api.files.create", PREVIEW),
    ("DELETE", "/v1/files/{file_id}"): RouteAccess("crew_api.files.delete", PREVIEW),
    # The machine owner, and an app credential that holds workflows.run and
    # workflows:run (crew_api_scopes judges it); an app only its own runs. Contract
    # test: test_crew_api_workflows.py.
    ("GET", "/v1/crew/workflows/runs"): RouteAccess("crew_api.workflows.runs.list", PREVIEW),
    ("POST", "/v1/crew/workflows/runs"): RouteAccess("crew_api.workflows.runs.start", PREVIEW),
    ("GET", "/v1/crew/workflows/runs/{run_id}"): RouteAccess(
        "crew_api.workflows.runs.read", PREVIEW
    ),
    ("POST", "/v1/crew/workflows/runs/{run_id}/cancel"): RouteAccess(
        "crew_api.workflows.runs.cancel", PREVIEW
    ),
    # The machine owner, and an app credential that holds schedules.manage and
    # schedules:manage (crew_api_scopes judges it), each on its own schedules.
    # Contract test: test_crew_api_schedules.py.
    ("GET", "/v1/crew/schedules"): RouteAccess("crew_api.schedules.list", PREVIEW),
    ("POST", "/v1/crew/schedules"): RouteAccess("crew_api.schedules.create", PREVIEW),
    ("PATCH", "/v1/crew/schedules/{schedule_id}"): RouteAccess(
        "crew_api.schedules.update", PREVIEW
    ),
    ("DELETE", "/v1/crew/schedules/{schedule_id}"): RouteAccess(
        "crew_api.schedules.delete", PREVIEW
    ),
    ("POST", "/v1/crew/schedules/{schedule_id}/run"): RouteAccess(
        "crew_api.schedules.run", PREVIEW
    ),
    # Connected computers, this computer's own side (feature preview). Owner dashboard
    # only (connected_computers/local_routes.py `_owner`); the action names are the
    # handlers' own audit operation names.
    ("GET", "/api/connected-computers/local/grants"): RouteAccess(
        "connected_computers.grants.read", UNSTABLE
    ),
    ("DELETE", "/api/connected-computers/local/grants/{grant_id}"): RouteAccess(
        "connected_computers.revoke", UNSTABLE
    ),
    ("POST", "/api/connected-computers/local/off"): RouteAccess(
        "connected_computers.off", UNSTABLE
    ),
    # Computer Use setup. Owner dashboard only (handlers/computer_use_setup._gate): 403 for
    # an app token, an internal caller and a non-owner. The read writes nothing and never
    # starts the driver.
    ("GET", "/api/computer-use/setup"): RouteAccess("computer_use.setup.read", UNSTABLE),
    # Runs one setup step: installs, verifies or restarts the driver, resets setup, or sets
    # the keystone's ``driver`` back to ``auto``.
    ("POST", "/api/computer-use/setup"): RouteAccess("computer_use.setup.run", UNSTABLE),
    # The owner's live stream of the window the agent drives. The machine owner alone
    # (handlers/computer_use_live): 403 for the internal secret, an app token, a
    # teammate and a non-owner. Visibility starts or stops a stream; ack records a paint.
    ("POST", "/api/computer-use/live/visibility"): RouteAccess(
        "computer_use.live.visibility", UNSTABLE
    ),
    ("POST", "/api/computer-use/live/ack"): RouteAccess("computer_use.live.ack", UNSTABLE),
    # The owner's desktop agent panel on macOS. The machine owner alone
    # (handlers/computer_use_desktop_agent): 403 for the internal secret, an app token, a
    # teammate and a non-owner; 404 off macOS. Read writes nothing; summon reads the
    # frontmost app; ask makes or reuses the desktop chat and seats its request context;
    # stop, pause and resume move the run; panel-input marks a click or key down on the
    # panel as its own, so the takeover check passes it over; settings-window reads System
    # Settings' window frame (bounds, layer and owner pid only) for the permission guide,
    # null unless the keystone is on; addressed asks whether an utterance the voice
    # session heard was meant for the agent, and stores nothing; opened carries the
    # panel's answer to an ``open_in_app`` (handlers/desktop_agent_sessions_routes.py).
    ("GET", "/api/computer-use/desktop-agent"): RouteAccess("desktop_agent.read", UNSTABLE),
    ("POST", "/api/computer-use/desktop-agent/summon"): RouteAccess(
        "desktop_agent.summon", UNSTABLE
    ),
    ("POST", "/api/computer-use/desktop-agent/ask"): RouteAccess("desktop_agent.ask", UNSTABLE),
    ("POST", "/api/computer-use/desktop-agent/stop"): RouteAccess("desktop_agent.stop", UNSTABLE),
    ("POST", "/api/computer-use/desktop-agent/pause"): RouteAccess("desktop_agent.pause", UNSTABLE),
    ("POST", "/api/computer-use/desktop-agent/resume"): RouteAccess(
        "desktop_agent.resume", UNSTABLE
    ),
    ("POST", "/api/computer-use/desktop-agent/panel-input"): RouteAccess(
        "desktop_agent.panel_input", UNSTABLE
    ),
    # The duplex voice socket, and the provider the owner picks for it.
    ("GET", "/api/computer-use/desktop-agent/voice"): RouteAccess("desktop_agent.voice", UNSTABLE),
    ("GET", "/api/computer-use/desktop-agent/voice-provider"): RouteAccess(
        "desktop_agent.voice_provider.read", UNSTABLE
    ),
    ("PUT", "/api/computer-use/desktop-agent/voice-provider"): RouteAccess(
        "desktop_agent.voice_provider", UNSTABLE
    ),
    ("POST", "/api/computer-use/desktop-agent/opened"): RouteAccess(
        "desktop_agent.opened", UNSTABLE
    ),
    ("GET", "/api/computer-use/desktop-agent/settings-window"): RouteAccess(
        "desktop_agent.settings_window", UNSTABLE
    ),
    # A verified app credential, or the owner gate and then the machine owner alone.
    # The owner's answer reads the model catalog, an app's reads its grant; writes nothing.
    # Contract test: test_crew_api_instance.py.
    ("GET", "/v1/crew/capabilities"): RouteAccess("crew_api.capabilities.read", PREVIEW),
    # A verified app credential, or the owner gate and then the machine owner alone.
    # The first call on a data home makes and keeps the instance id
    # (relay_client.lease.crew_instance_id), so the verb is not ``read``; it changes
    # nothing after that.
    ("GET", "/v1/crew/info"): RouteAccess("crew_api.info.resolve", PREVIEW),
    # An app credential reads the grant it was issued for (crew_api_grant_self); a
    # first-party session is answered 404. Reads only.
    # Contract test: test_crew_api_grant_self.py.
    ("GET", "/v1/crew/grant"): RouteAccess("crew_api.grant.read", PREVIEW),
    # No bearer, entry port only: an entry grant's client id and secret buy a 5-minute
    # token (crew_api_entry_grants); 404 anywhere else. Contract test:
    # test_crew_api_entry_grants.py.
    ("POST", "/v1/crew/token"): RouteAccess("crew_api.token.create", PREVIEW),
    # A verified app credential lists the Bots of its grant; otherwise the owner gate
    # and then the machine owner alone, who lists every Bot. Reads only.
    # Contract test: test_crew_api_bots.py.
    ("GET", "/v1/crew/bots"): RouteAccess("crew_api.bots.list", PREVIEW),
    # An installed App's credential that holds bots:create and bots.create; the owner's
    # session is 422 (crew_api_bot_create). Contract test: test_crew_api_bot_create.py.
    ("POST", "/v1/crew/bots"): RouteAccess("crew_api.bots.create", PREVIEW),
    # The user's dashboard chats as metadata (crew_api_chats): a verified app credential
    # whose grant holds the chat list scope (with chats:write, its own chats too), or the
    # owner gate and then the machine owner or a Shared Crew teammate (crew_api_teammate).
    # Reads only.
    # Contract tests: test_crew_api_chats.py, test_crew_api_teammate_chats.py.
    ("GET", crew_api_chat_names.PATH): RouteAccess("crew_api.chats.list", PREVIEW),
    # Creates one through the dashboard's own create (crew_api_chat_create): the owner
    # gate and then the machine owner; an app with chats:write makes its own chat
    # (crew_api_app_chats). Contract tests: test_crew_api_chat_create.py,
    # test_crew_api_app_chats.py.
    ("POST", crew_api_chat_names.PATH): RouteAccess("crew_api.chats.create", PREVIEW),
    # One listed chat's finished turns as output items (crew_api_chat_items): the owner
    # gate and then the machine owner or a teammate; an app with chats:write, the turns it
    # started in its own chat. Reads only.
    # Contract test: test_crew_api_chat_items.py.
    ("GET", crew_api_chat_names.ITEMS_PATH): RouteAccess("crew_api.chats.items.list", PREVIEW),
    # One change to one of those chats: its title or its language model
    # (crew_api_chat_edit), through the dashboard's own path for each: the owner gate
    # and then the machine owner alone; no app. Contract test: test_crew_api_chat_edit.py.
    ("PATCH", crew_api_chat_names.CHAT_PATH): RouteAccess("crew_api.chats.update", PREVIEW),
    # The running turn of one of those chats as Responses stream events
    # (crew_api_chat_stream_route): the machine owner, and an app with chats:write on a
    # turn it started in its own chat. Reads only. Contract test: test_crew_api_chat_stream.py.
    ("GET", crew_api_chat_names.PATH + "/{chat_id}/stream"): RouteAccess(
        "crew_api.chats.stream.read", PREVIEW
    ),
    # Sends a text message to one of those chats (crew_api_chat_send), through the
    # dashboard's own send: the machine owner, and an app with chats:write to its own chat.
    # Contract test: test_crew_api_chat_send.py.
    ("POST", crew_api_chat_names.MESSAGES_PATH): RouteAccess(
        "crew_api.chats.messages.create", PREVIEW
    ),
    # Close one of those chats, with the workers it manages, and open a closed one again
    # (crew_api_chat_close), through the dashboard's own close and reopen: the machine
    # owner; an app with chats:write closes its own chat, and reopens none.
    # Contract test: test_crew_api_chat_close.py.
    ("POST", crew_api_chat_names.CLOSE_PATH): RouteAccess("crew_api.chats.close", PREVIEW),
    ("POST", crew_api_chat_names.REOPEN_PATH): RouteAccess("crew_api.chats.reopen", PREVIEW),
    # Stops the running turn of one of those chats (crew_api_chat_cancel), through the
    # dashboard's own Stop: the machine owner, and an app with chats:write on a turn it
    # started.
    # Contract test: test_crew_api_chat_cancel.py.
    ("POST", crew_api_chat_names.CANCEL_PATH): RouteAccess("crew_api.chats.turn.cancel", PREVIEW),
    # Lists, takes back and runs the messages that wait in one of those chats
    # (crew_api_chat_queue), through the dashboard's own queue handlers: the machine owner,
    # and an app with chats:write on what it queued. Contract test: test_crew_api_chat_queue.py.
    ("GET", crew_api_chat_names.QUEUE_PATH): RouteAccess("crew_api.chats.queue.list", PREVIEW),
    ("DELETE", crew_api_chat_names.QUEUED_PATH): RouteAccess(
        "crew_api.chats.queue.delete", PREVIEW
    ),
    ("POST", crew_api_chat_names.RUN_QUEUED_PATH): RouteAccess("crew_api.chats.queue.run", PREVIEW),
    # One Bot's goals and its saved reports (crew_api_bot_goals), behind the same two
    # checks as the Bot list: a verified app credential reads a Bot of its grant, the
    # machine owner any Bot. Contract test: test_crew_api_bot_goals.py.
    ("GET", "/v1/crew/bots/{bot_id}/goals"): RouteAccess("crew_api.bots.goals.read", PREVIEW),
    ("GET", "/v1/crew/bots/{bot_id}/reports"): RouteAccess(
        "crew_api.bots.reports.resolve", PREVIEW
    ),
    # Wake one of those Bots with a ref alone (crew_api_bot_wake): a verified app
    # credential that holds bots:wake wakes a Bot in its grant's range, the machine
    # owner any Bot. Starts a turn. Contract test: test_crew_api_bot_wake.py.
    ("POST", "/v1/crew/bots/{bot_id}/wake"): RouteAccess("crew_api.bots.wake", PREVIEW),
    # Bot messaging for the Bot page (crew_api_bot_messaging): the owner gate for every caller,
    # then a call to the running bot messaging server's UI tools. The GETs read only; the
    # others write to the chat's event log. No contract test yet, so unstable.
    ("GET", "/v1/crew/bot-messaging/users"): RouteAccess(
        "crew_api.bot_messaging.users.list", UNSTABLE
    ),
    ("GET", "/v1/crew/bot-messaging/conversations"): RouteAccess(
        "crew_api.bot_messaging.conversations.list", UNSTABLE
    ),
    ("GET", "/v1/crew/bot-messaging/conversations/{conversation_id}/messages"): RouteAccess(
        "crew_api.bot_messaging.messages.list", UNSTABLE
    ),
    ("POST", "/v1/crew/bot-messaging/conversations/{conversation_id}/messages"): RouteAccess(
        "crew_api.bot_messaging.messages.create", UNSTABLE
    ),
    ("POST", "/v1/crew/bot-messaging/conversations/{conversation_id}/read"): RouteAccess(
        "crew_api.bot_messaging.read.mark", UNSTABLE
    ),
    (
        "PUT",
        "/v1/crew/bot-messaging/conversations/{conversation_id}/messages/{message_id}/reactions/{name}",
    ): RouteAccess("crew_api.bot_messaging.reactions.add", UNSTABLE),
    (
        "DELETE",
        "/v1/crew/bot-messaging/conversations/{conversation_id}/messages/{message_id}/reactions/{name}",
    ): RouteAccess("crew_api.bot_messaging.reactions.remove", UNSTABLE),
    ("POST", "/v1/crew/bot-messaging/channels"): RouteAccess(
        "crew_api.bot_messaging.channels.create", UNSTABLE
    ),
    ("PUT", "/v1/crew/bot-messaging/conversations/{conversation_id}/members/{member}"): RouteAccess(
        "crew_api.bot_messaging.members.add", UNSTABLE
    ),
    (
        "DELETE",
        "/v1/crew/bot-messaging/conversations/{conversation_id}/members/{member}",
    ): RouteAccess("crew_api.bot_messaging.members.remove", UNSTABLE),
    (
        "PUT",
        "/v1/crew/bot-messaging/conversations/{conversation_id}/bots/{bot}/listen",
    ): RouteAccess("crew_api.bot_messaging.listen.set", UNSTABLE),
    ("GET", "/v1/crew/bot-messaging/status"): RouteAccess(
        "crew_api.bot_messaging.status.read", UNSTABLE
    ),
    # A Bot's home channel, made on first open: everyone the owner gate admits.
    ("PUT", "/v1/crew/bot-messaging/bots/{bot}/home"): RouteAccess(
        "crew_api.bot_messaging.home.open", UNSTABLE
    ),
    # Owner dashboard only (handlers/project_mcp_approve.py); the mcp.project_server
    # card's Apply. Records the approval and restarts open chats.
    ("POST", "/api/mcp/project-servers/approve"): RouteAccess(
        "mcp.project_servers.approve", UNSTABLE
    ),
    # Owner dashboard only (handlers/mcp_client_secret.py): store or remove an MCP
    # server's OAuth client secret in the MCP sign-in vault. The secret is in the
    # body only and is never echoed.
    ("POST", "/api/mcp/client-secret"): RouteAccess("mcp.client_secret.set", UNSTABLE),
    ("POST", "/api/mcp/client-secret/clear"): RouteAccess("mcp.client_secret.clear", UNSTABLE),
    # Owner dashboard only (handlers/mcp_sources.py), the writes the owner's alone: the
    # MCP stores and registries a search asks. A write saves that list, and a registry's
    # key in the vault; no key is echoed.
    ("GET", "/api/mcp/sources"): RouteAccess("mcp.sources.read", UNSTABLE),
    ("POST", "/api/mcp/sources"): RouteAccess("mcp.sources.add", UNSTABLE),
    ("PATCH", "/api/mcp/sources/{id}"): RouteAccess("mcp.sources.update", UNSTABLE),
    ("DELETE", "/api/mcp/sources/{id}"): RouteAccess("mcp.sources.remove", UNSTABLE),
    # The owner or a teammate, as the Discord config read
    # (messaging_api/discord_settings.py); one read-only call to Discord, writes nothing.
    ("GET", "/api/discord/intents"): RouteAccess("discord.intents.read", UNSTABLE),
    # The machine owner alone (handlers/gateway_cutover.py): the shared owner gate, with
    # this path among teammate_access's owner-only routes, so a teammate, an app token
    # and an internal caller are refused. Writes the live-target pointer and restarts
    # the gateway into the checkout it names.
    ("POST", "/api/gateway/live-target/cutover"): RouteAccess(
        "gateway.live_target.cutover", UNSTABLE
    ),
    # The same gate: the way back to the installed build. Clears the pointer and the
    # service definition and restarts the gateway.
    ("POST", "/api/gateway/live-target/restore"): RouteAccess(
        "gateway.live_target.restore", UNSTABLE
    ),
    # Only an app token whose app holds the route's exact permissions.api entry
    # (handlers/gateway_cutover.py). Reads the pointer state and the gateway's service
    # facts; writes nothing.
    ("GET", "/api/gateway/live-target"): RouteAccess("gateway.live_target.read", UNSTABLE),
    # The same gate: take, renew and release a removal lease, which holds a cutover off
    # while it lives.
    ("POST", "/api/gateway/live-target/removal-lease"): RouteAccess(
        "gateway.live_target.removal_lease.take", UNSTABLE
    ),
    ("PUT", "/api/gateway/live-target/removal-lease"): RouteAccess(
        "gateway.live_target.removal_lease.renew", UNSTABLE
    ),
    ("DELETE", "/api/gateway/live-target/removal-lease"): RouteAccess(
        "gateway.live_target.removal_lease.release", UNSTABLE
    ),
    # The machine owner's own session alone (dashboard/handlers_hosts_attach.py): the
    # shared owner gate with these paths among teammate_access's owner-only routes, then
    # the host owner; an app token, a teammate and an internal caller are refused. An
    # app's page reaches them through =/api/hosts/attached, /api/hosts/attached/*/check
    # and /api/hosts/attached/*/detach. Attach records a machine for an app and runs one
    # preflight over ssh; detach stops this product's pods there and forgets it.
    ("POST", "/api/hosts/attached"): RouteAccess("hosts.attached.attach", UNSTABLE),
    ("GET", "/api/hosts/attached"): RouteAccess("hosts.attached.read", UNSTABLE),
    ("POST", "/api/hosts/attached/{job_id}/check"): RouteAccess("hosts.attached.check", UNSTABLE),
    ("POST", "/api/hosts/attached/{job_id}/detach"): RouteAccess("hosts.attached.detach", UNSTABLE),
    # Owner dashboard only, and only for the caller's own live tab; an internal
    # (agent) or app caller is refused (dashboard/handlers/guide_link.py).
    ("POST", "/api/guide/open"): RouteAccess("guide.open", UNSTABLE),
    # Public: the static SPA shell for the person's own navigation, else a redirect
    # to a route from packaged data (dashboard/handlers/guide_link.py).
    ("GET", "/go/{kind}/{target}"): RouteAccess("guide.link.page", UNSTABLE),
    # Owner dashboard only (handlers/kas_login.py). Lists the stored company sign-in's
    # Kiro profiles and registers a login that waits for a pick; stores nothing itself.
    ("POST", "/api/kas-login/profiles"): RouteAccess("kas_login.begin_profile_choice", UNSTABLE),
    # Owner dashboard only (handlers/kas_api_key.py): save the KIRO_API_KEY the
    # built-in engine signs in with, with its settings, or take it out again.
    ("POST", "/api/kas-login/api-key"): RouteAccess("kas_login.api_key_save", UNSTABLE),
    ("POST", "/api/kas-login/api-key/remove"): RouteAccess("kas_login.api_key_remove", UNSTABLE),
    # Owner dashboard only (handlers/kas_bundle.py). Writes the data home's one marker
    # that the Kiro CLI removal notice was read (kiro_cli_removed_notice).
    ("POST", "/api/kas-bundle/kiro-cli-notice/dismiss"): RouteAccess(
        "kas_bundle.kiro_cli_notice.dismiss", UNSTABLE
    ),
    # The gateway's Do Not Disturb (messaging_api/notifications.py): the read is open
    # like the channel list; the write takes the channel settings gate (owner or
    # teammate, never another dashboard session).
    ("GET", "/api/notifications/dnd"): RouteAccess("notifications.dnd.read", UNSTABLE),
    ("PUT", "/api/notifications/dnd"): RouteAccess("notifications.dnd.change", UNSTABLE),
    # Smart notification's waiting list (handlers/notification_inbox.py): refuses an
    # app token and any session that is neither the owner nor a collaborator, and
    # gives each source to the callers its own read gives it. It first marks read the
    # notes whose wait has ended elsewhere (inbox_settle.settle_ended_waits).
    ("GET", "/api/notifications/inbox"): RouteAccess("notifications.inbox.refresh", UNSTABLE),
    # Owner dashboard only: a relay Crew's inbox reply, read by the desktop app, redacted for
    # that same bell. It stores nothing.
    ("POST", "/api/relay-viewer/redact"): RouteAccess("relay_viewer.redact", UNSTABLE),
    # Takes waits off that list without answering them (messaging_api/notifications.py):
    # the owner or a teammate, as every other feed write.
    ("POST", "/api/notifications/inbox/dismiss"): RouteAccess(
        "notifications.inbox.dismiss", UNSTABLE
    ),
    # Mutes the kind of the note it names, as the channel settings do: the owner or a
    # teammate. A note that asks for an answer is refused.
    ("POST", "/api/notifications/mute"): RouteAccess("notifications.mute", UNSTABLE),
    # A Bot's note (messaging_api/notifications.py): the owner gate admits the owner or
    # an admitted teammate and refuses app tokens, internal callers and other dashboard
    # sessions. A relayed pane is also refused for the answer and Undo.
    ("POST", "/api/notifications/feedback"): RouteAccess("notifications.feedback.record", UNSTABLE),
    ("GET", "/api/notifications/bot-rules"): RouteAccess("notifications.bot_rules.read", UNSTABLE),
    ("DELETE", "/api/notifications/bot-rules"): RouteAccess(
        "notifications.bot_rules.remove", UNSTABLE
    ),
    # Gateway auth middleware; an app token is answered 404 and SEL-audited, as the
    # usage series read (handlers/usage_wrapped.py). Reads the usage shards only.
    ("GET", "/api/usage/wrapped"): RouteAccess("usage.wrapped.read", UNSTABLE),
    # Owner dashboard only, from this machine's own browser; never an app token or
    # an internal caller (slack_shared_access.py). Writes one listed person's role
    # or name to the people record.
    ("PUT", "/api/slack/shared-access/users/{user_id}"): RouteAccess(
        "slack.shared_access.set_person", UNSTABLE
    ),
    # Gateway auth middleware, a dashboard session only (an app token is refused),
    # and only the credential family that lent the link (mobile_link_status.py).
    # Reads whether that link has been opened; mints and writes nothing.
    ("POST", "/api/auth/mobile-link/status"): RouteAccess("mobile_link.status", UNSTABLE),
    # The owner or a teammate, like the install routes (the theme write gate, no
    # internal-path entry); the same governance admission, audited as `api_themes_refresh`.
    ("POST", "/api/themes/{slug}/refresh"): RouteAccess("themes.refresh", UNSTABLE),
    # Owner dashboard only, gated like the other /api/source reads
    # (handlers/source_providers.py). Reads one change or issue title for a chip
    # hover; writes nothing.
    ("POST", "/api/source/title"): RouteAccess("source.title.read", UNSTABLE),
}
