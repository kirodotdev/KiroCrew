"""Route registration for SSO login, terminal, projects, channels, auth tokens, instances,
cloud, relay viewer.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import (
    handlers,
    handlers_channel,
    handlers_cloud,
    handlers_cloud_instance_types,
    handlers_cloud_launch_close,
    handlers_cloud_signin_skip,
    handlers_crew_turn,
    handlers_instances,
    handlers_project,
)
from kiro_crew.dashboard.handlers import (
    connected_server_desktop_runner,
    connected_server_folders,
    connected_server_harness_sign_ins,
    connected_server_idle,
    connected_server_secrets,
    connected_server_share,
    connected_servers,
    external_terminal,
    harness_remote_login,
)
from kiro_crew.dashboard.handlers.auth_mobile import (
    api_auth_mobile_link,
    api_auth_mobile_link_status,
)
from kiro_crew.dashboard.handlers.auth_refresh import (
    api_auth_logout,
    api_auth_me,
    api_auth_refresh,
)
from kiro_crew.dashboard.handlers.mobile_connect import api_mobile_connect_methods
from kiro_crew.dashboard.handlers.pod_host_sign_in import (
    api_pod_host_sign_in_refused,
    api_pod_host_sign_in_token,
)
from kiro_crew.dashboard.handlers.pod_sign_in import (
    api_pod_sign_in_get,
    api_pod_sign_in_remove,
    api_pod_sign_in_save,
)
from kiro_crew.dashboard.handlers.relay_viewer import (
    api_relay_viewer_browser_open,
    api_relay_viewer_crews,
    api_relay_viewer_crews_seen,
    api_relay_viewer_token,
)
from kiro_crew.platform import current_context, safe_context_call


async def _lazy_pane_relay(request: web.Request) -> web.StreamResponse:
    """Serve the pane relay, importing its implementation on the FIRST request.

    The relay module (``instance_pane_relay_route``) pulls in the generated
    500-entry route allowlist, the classifier and compiled regexes. Importing that
    at route-registration time would pay its cost on EVERY gateway boot, including
    the common case where ``instances.pane_relay`` is off and the relay answers a
    plain 404 -- work on the boot path for a disabled subsystem, which the repo's
    boot-path rule forbids. Deferring the import to the first request keeps the
    disabled path free of the module graph entirely; the handler itself returns a
    404 at once when the setting is off, so an unused relay is never imported.
    """
    from kiro_crew.dashboard import instance_pane_relay_route

    return await instance_pane_relay_route.api_instance_pane_relay(request)


async def _lazy_pane_relay_mint(request: web.Request) -> web.StreamResponse:
    """The capability mint, imported on its first request like the relay itself."""
    from kiro_crew.dashboard import instance_pane_relay

    return await instance_pane_relay.api_instances_pane_relay(request)


async def _lazy_pane_relay_renew(request: web.Request) -> web.StreamResponse:
    """The capability renewal, imported on its first request like the relay itself."""
    from kiro_crew.dashboard import instance_pane_relay

    return await instance_pane_relay.api_instances_pane_relay_renew(request)


async def _lazy_pane_doc_relay(request: web.Request) -> web.StreamResponse:
    """Serve one relayed document, importing its module on the first request
    (same reason as :func:`_lazy_pane_relay`)."""
    from kiro_crew.dashboard import instance_pane_doc_relay

    return await instance_pane_doc_relay.api_instance_doc_relay(request)


def register(app: web.Application) -> None:
    """Register the connections routes on *app*."""
    # SSO login WS: an edition may supply the real login handler (CPP
    # DashboardContributor.sso_login_handler); the public Default returns None so the
    # built-in stub stays bound. Fail-closed via the canonical safe_context_call.
    _sso_login_handler = (
        safe_context_call(
            lambda: current_context().dashboard.sso_login_handler(),
            fallback=None,
            log_message="dashboard.sso_login_handler lookup failed; using built-in stub",
        )
        or handlers.api_sso_login_ws
    )
    app.router.add_get("/api/sso-login", _sso_login_handler)
    # Terminal (CLI panel)
    app.router.add_get("/api/ws/terminal/{session_id}", handlers.api_terminal_ws)
    app.router.add_post("/api/terminal/sessions", handlers.api_terminal_create)
    app.router.add_get("/api/terminal/sessions", handlers.api_terminal_list)
    app.router.add_post("/api/terminal/redact", handlers.api_terminal_redact)
    app.router.add_post("/api/terminal/complete", handlers.api_terminal_complete)
    app.router.add_delete("/api/terminal/sessions/{session_id}", handlers.api_terminal_delete)
    # External terminal app: the owner's approval, then the desktop shell's
    # machine-only redemption (see handlers/external_terminal.py).
    app.router.add_post("/api/terminal/external", external_terminal.api_terminal_external)
    app.router.add_post(
        "/api/terminal/external-grant", external_terminal.api_terminal_external_grant
    )
    app.router.add_get("/api/taskrunner/refine", handlers.api_taskrunner_refine_status)
    app.router.add_post("/api/taskrunner/refine", handlers.api_taskrunner_refine)
    app.router.add_post("/api/taskrunner/refine/cancel", handlers.api_taskrunner_refine_cancel)
    app.router.add_post("/api/taskrunner/refine/answer", handlers.api_taskrunner_refine_answer)

    # Projects
    app.router.add_get("/api/projects", handlers_project.api_projects_list)
    app.router.add_get("/api/projects/{id}", handlers_project.api_project_get)
    app.router.add_post("/api/projects", handlers_project.api_project_create)
    app.router.add_put("/api/projects/{id}", handlers_project.api_project_update)
    app.router.add_delete("/api/projects/{id}", handlers_project.api_project_delete)

    # Channels
    app.router.add_get("/api/channels/presets", handlers_channel.api_channel_presets)
    app.router.add_get("/api/channels", handlers_channel.api_channels_list)
    app.router.add_post("/api/channels", handlers_channel.api_channel_create)
    app.router.add_get("/api/channels/{id}", handlers_channel.api_channel_get)
    app.router.add_delete("/api/channels/{id}", handlers_channel.api_channel_close)
    app.router.add_post(
        "/api/channels/{id}/clear-context", handlers_channel.api_channel_clear_context
    )
    app.router.add_post("/api/channels/{id}/messages", handlers_channel.api_channel_post)
    app.router.add_post("/api/channels/{id}/agents", handlers_channel.api_channel_add_agent)
    app.router.add_patch(
        "/api/channels/{id}/agents/{aid}", handlers_channel.api_channel_update_agent
    )
    app.router.add_delete(
        "/api/channels/{id}/agents/{aid}", handlers_channel.api_channel_dismiss_agent
    )
    app.router.add_post(
        "/api/channels/{id}/agents/{aid}/wake", handlers_channel.api_channel_wake_agent
    )
    app.router.add_post(
        "/api/channels/{id}/agents/{aid}/approve", handlers_channel.api_channel_approve_agent
    )

    # OAuth-style refresh tokens for dashboard auth. POST /api/auth/refresh and
    # POST /api/auth/logout self-authenticate via the refresh cookie (the
    # token_auth middleware exempts them); GET /api/auth/me and POST
    # /api/auth/mobile-link are gated by the standard access-cookie auth.
    app.router.add_get("/api/auth/me", api_auth_me)
    app.router.add_post("/api/auth/mobile-link", api_auth_mobile_link)
    # Read-only: whether a link this caller's credential family lent has been opened yet.
    app.router.add_post("/api/auth/mobile-link/status", api_auth_mobile_link_status)
    # Phone-connection method listing (CPP mobile_connect seam + governance
    # filter). Same auth floor as mobile-link's read half.
    app.router.add_get("/api/mobile-connect/methods", api_mobile_connect_methods)
    app.router.add_post("/api/auth/refresh", api_auth_refresh)
    app.router.add_post("/api/auth/logout", api_auth_logout)

    # Instances (multi-instance management) — owner-only, gated by instances.enabled
    app.router.add_get("/api/instances", handlers_instances.api_instances_list)
    app.router.add_get(
        "/api/instances/search-sessions", handlers_instances.api_instances_search_sessions
    )
    app.router.add_get("/api/instances/versions", handlers_instances.api_instances_versions)
    app.router.add_get("/api/instances/bots", handlers_instances.api_instances_bots)
    app.router.add_post("/api/instances", handlers_instances.api_instances_add)
    app.router.add_patch("/api/instances/{id}", handlers_instances.api_instances_update)
    app.router.add_delete("/api/instances/{id}", handlers_instances.api_instances_remove)
    app.router.add_get("/api/instances/{id}/status", handlers_instances.api_instances_status)
    app.router.add_post("/api/instances/{id}/connect", handlers_instances.api_instances_connect)
    app.router.add_post(
        "/api/instances/{id}/refresh-token", handlers_instances.api_instances_refresh_token
    )
    # Mint a pane-relay capability (RFC rfc-remote-crew-pane-relay, Phase 1a):
    # owner-only, refused while instances.pane_relay is off and unless the
    # forward is up. Registered BEFORE the catch-all proxy route so `{path:.*}`
    # cannot swallow it.
    app.router.add_post("/api/instances/{id}/pane-relay", _lazy_pane_relay_mint)
    # Renew a live capability, carrying its ORIGINAL one-hour hard deadline forward
    # so a long-open pane cannot extend relay authority past it by renewing.
    app.router.add_post("/api/instances/{id}/pane-relay/renew", _lazy_pane_relay_renew)
    # The pane relay itself: ANY method under /instance-pane/<capability>/...,
    # on the hub's own origin, forwarded to one instance's loopback forward. The
    # capability (first path segment) is the only proof; the auth middleware
    # exempts the exact "/instance-pane/" prefix, and this route validates the
    # capability and answers a plain 404 for any that does not. Dark until
    # instances.pane_relay is on. Registered here with the other instance routes.
    app.router.add_route("*", "/instance-pane/{tail:.*}", _lazy_pane_relay)
    # One model-written document a relayed pane loads, under a per-document
    # capability bound to that path (the pane relay redirects here), so the
    # document never sees the pane capability. GET only; same prefix exemption.
    app.router.add_get("/instance-doc/{tail:.*}", _lazy_pane_doc_relay)
    # Chained-crew mint: a hub that reaches this crew by riding one of OUR
    # forwards has no key for it, so it asks us to mint with its own dashboard
    # port as the token's embed-parent claim. Registered here, before the
    # catch-all proxy route, so `{path:.*}` cannot swallow it.
    app.router.add_post(
        "/api/instances/{id}/embed-token", handlers_instances.api_instances_embed_token
    )
    app.router.add_post(
        "/api/instances/{id}/disconnect", handlers_instances.api_instances_disconnect
    )
    app.router.add_post("/api/instances/{id}/restart", handlers_instances.api_instances_restart)
    # Explicit "Update remote": runs the crew's own `kirocrew update`, then a
    # restart, as a background job polled on the same path.
    app.router.add_post(
        "/api/instances/{id}/update", handlers_instances.api_instances_update_remote
    )
    app.router.add_get(
        "/api/instances/{id}/update", handlers_instances.api_instances_update_remote_status
    )
    app.router.add_post(
        "/api/instances/{id}/send-session", handlers_instances.api_instances_send_session
    )
    # One turn against a HEADLESS remote crew (Fargate or MicroVM), which has no
    # dashboard to embed and serves only a turn route. The gateway is the client
    # because the crew's control secret must not reach the browser. Registered
    # BEFORE the catch-all proxy route so `{path:.*}` cannot swallow it, and NOT
    # through that proxy: it is fenced to the `api/chat` prefixes and a widening
    # that reached the turn route would reach the crew's control surface too.
    app.router.add_post("/api/instances/{id}/crew-turn", handlers_crew_turn.api_crew_turn)
    # Peer capability read — the per-instance counterpart to the local
    # /api/agents, /api/models, /api/effort-levels and /api/workspaces, for a
    # session whose turns run on that peer. Registered BEFORE the catch-all
    # proxy route so `{path:.*}` cannot swallow it.
    app.router.add_get(
        "/api/instances/{id}/capabilities", handlers_instances.api_instances_capabilities
    )
    # The peer's YOLO flag only, for the crew window's
    # approval-mode picker. Its own route so the window's poll reads one peer
    # endpoint, not the whole roster. Also BEFORE the catch-all.
    app.router.add_get(
        "/api/instances/{id}/approval-state", handlers_instances.api_instances_approval_state
    )
    # Peer live-session read for the merged-sessions sidebar. A dedicated route
    # rather than a bare proxy hop because the peer's reply needs a hub-side
    # filter: the peer lists the slots THIS hub drives for its own
    # remote-execution bindings, and without that filter one conversation renders
    # twice (see api_instances_chat_slots). Also registered BEFORE the catch-all.
    app.router.add_get(
        "/api/instances/{id}/chat-slots", handlers_instances.api_instances_chat_slots
    )
    # Generic chat proxy — the carrier for the remote-crew chat view. Forwards
    # a bounded slice of the peer's /api surface over the already-open tunnel;
    # method/path policy lives in the handler (see api_instances_proxy).
    app.router.add_route(
        "*", "/api/instances/{id}/proxy/{path:.*}", handlers_instances.api_instances_proxy
    )

    # Cloud provisioning (owner-only, user-initiated) — provision a Kiro Crew
    # instance in the user's own AWS account as a durable launch job.
    app.router.add_get("/api/cloud/preflight", handlers_cloud.api_cloud_preflight)
    app.router.add_get("/api/cloud/iam-policy", handlers_cloud.api_cloud_iam_policy)
    # The lanes the Set-up tab may offer (CPP remote_provisioners seam); the
    # built-in EC2 lane plus whatever the edition composes in.
    app.router.add_get("/api/cloud/provisioners", handlers_cloud.api_cloud_provisioners)
    app.router.add_get("/api/cloud/identity", handlers_cloud.api_cloud_identity)
    # The EC2 instance types a Region offers, for the launch form's custom type.
    app.router.add_get(
        "/api/cloud/instance-types", handlers_cloud_instance_types.api_cloud_instance_types
    )
    app.router.add_get("/api/cloud/launch", handlers_cloud.api_cloud_launch_list)
    app.router.add_post("/api/cloud/launch", handlers_cloud.api_cloud_launch_create)
    app.router.add_get("/api/cloud/launch/{id}", handlers_cloud.api_cloud_launch_get)
    app.router.add_delete(
        "/api/cloud/launch/{id}", handlers_cloud_launch_close.api_cloud_launch_delete
    )
    # The ECS task a Fargate launch started, read live: the cloud panel's
    # liveness source for that lane (the EC2 lane's is the Instances registry).
    app.router.add_get("/api/cloud/launch/{id}/task", handlers_cloud.api_cloud_launch_task)
    app.router.add_post("/api/cloud/launch/{id}/cancel", handlers_cloud.api_cloud_launch_cancel)
    # Forgets an app's host whose removal kept failing: its own path, so an app page
    # can declare it without the launch, cancel and delete routes.
    app.router.add_post(
        "/api/cloud/launch/{id}/forget", handlers_cloud_launch_close.api_cloud_launch_forget
    )
    app.router.add_post("/api/cloud/launch/{id}/signin", handlers_cloud.api_cloud_launch_signin)
    # Re-runs ONLY the sign-in step on a crew that ended up unsigned; never
    # re-provisions (see api_cloud_launch_signin_restart).
    app.router.add_post(
        "/api/cloud/launch/{id}/signin/restart",
        handlers_cloud.api_cloud_launch_signin_restart,
    )
    app.router.add_post(
        "/api/cloud/launch/{id}/signin/skip",
        handlers_cloud_signin_skip.api_cloud_launch_signin_skip,
    )
    app.router.add_post("/api/cloud/{tag}/stop", handlers_cloud.api_cloud_stop)
    app.router.add_post("/api/cloud/{tag}/start", handlers_cloud.api_cloud_start)
    app.router.add_delete("/api/cloud/{tag}", handlers_cloud.api_cloud_destroy)

    # Relay viewer (off by default): the owner's list of remote Crews, and the
    # desktop app's access token mint (loopback plus the local secret, checked in
    # the handler, which token auth lets through for POST only).
    app.router.add_get("/api/relay-viewer/crews", api_relay_viewer_crews)
    app.router.add_post("/api/relay-viewer/crews/seen", api_relay_viewer_crews_seen)
    app.router.add_post("/api/relay-viewer/token", api_relay_viewer_token)
    # A browser tab's open: the gateway keeps the grant and relays the Crew.
    app.router.add_post("/api/relay-viewer/browser-open", api_relay_viewer_browser_open)
    # Kiro Crew Servers the owner connected: connect, list, open, disconnect.
    connected_servers.install(app)
    app.router.add_get("/api/connected-servers", connected_servers.api_connected_servers)
    app.router.add_post(
        "/api/connected-servers/probe", connected_servers.api_connected_servers_probe
    )
    app.router.add_post(
        "/api/connected-servers/connect", connected_servers.api_connected_servers_connect
    )
    app.router.add_post(
        "/api/connected-servers/connect/finish",
        connected_servers.api_connected_servers_connect_finish,
    )
    app.router.add_get(
        "/api/connected-servers/connect/status",
        connected_servers.api_connected_servers_connect_status,
    )
    # GET only (no HEAD): token auth lets just GET through; ``state`` is the gate.
    app.router.add_get(
        "/api/connected-servers/callback",
        connected_servers.api_connected_servers_callback,
        allow_head=False,
    )
    app.router.add_delete(
        "/api/connected-servers/{server_id}", connected_servers.api_connected_server_delete
    )
    # The harness sign-ins a server keeps for this member, set from this computer.
    connected_server_harness_sign_ins.install(app)
    # The secrets a server keeps for this member's chats on its runners.
    connected_server_secrets.install(app)
    # Settings > Agent Harness: a harness's account sign-in for Kiro Crew Servers.
    harness_remote_login.install(app)
    # The shared folders on a server: list, make, share, delete, their sessions.
    connected_server_folders.install(app)
    # Share a sidebar folder or a chat on a server, and post its turns there.
    connected_server_share.install(app)
    # A server may run its person's own work on this computer; on per server
    # until turned off on its card. Starts the runner service with the app.
    connected_server_desktop_runner.install(app)
    # How soon a server hands back this person's idle runner, per server.
    connected_server_idle.install(app)
    # A pod's own gateway borrows this host's Crew sign-in (off by default): token
    # auth lets these through only while the preview is on, and the handler admits
    # only the named pod's gateway process on this gateway's unix socket.
    app.router.add_post("/api/pods/host-sign-in/token", api_pod_host_sign_in_token)
    app.router.add_post("/api/pods/host-sign-in/refused", api_pod_host_sign_in_refused)
    # How the pods `kirocrew pod up` starts sign in, and the Kiro API key they use.
    # The machine owner sets the key; an app granted these routes changes the mode only.
    app.router.add_get("/api/pods/sign-in", api_pod_sign_in_get)
    app.router.add_post("/api/pods/sign-in", api_pod_sign_in_save)
    app.router.add_post("/api/pods/sign-in/remove", api_pod_sign_in_remove)
