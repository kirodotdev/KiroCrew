"""The internal API path sets the dashboard's request barriers classify by.

Which paths only internal processes may call (loopback plus ``X-Internal-Secret``),
which the browser may also call, and the constants the deny-audit, CSRF and audit
layers read with them. Pure data (a shipped built-in app's exact strict paths, read
from its host grants, are data too):
``kiro_crew.dashboard.server`` imports every name here and is the only module that
does, so the server's binding is the one its owners read and the one a test rebinds.
"""

from __future__ import annotations

from kiro_crew.apps.builtin_host_grants import (
    strict_internal_paths as _builtin_strict_internal_paths,
)

# Strict internal API paths — exact paths that ONLY internal processes
# (mcp-core, doctor, cron) call, never the browser. Access requires loopback
# AND a matching ``X-Internal-Secret`` header; non-loopback is always denied. A
# loopback request with no secret falls through to cookie auth, which admits only
# the owner's or a teammate's dashboard session (an app token stays under its own
# scope); every other dashboard session is refused 403 ``owner_only`` (see
# token_auth.token_auth_middleware).
#
# Module-level and shared by BOTH ``start_dashboard`` and ``start_api_server``
# so the two entrypoints can never drift: the ``--slack-only`` headless server
# must gate exactly the same MCP tool routes the dashboard does. Drift here —
# headless mounting no token auth at all — is an auth bypass. Keep this as the
# single source of truth.
_STRICT_INTERNAL_API_PATHS = frozenset(
    {
        "/api/send-message",
        "/api/delete-message",
        "/api/update-message",
        # The ``browser`` MCP tool's op leg onto the Browser Harness: the shim posts
        # one op, the gateway runs it on its supervisor. MCP-only, no browser caller,
        # so STRICT; the handler re-asserts ``internal_auth``.
        "/api/browser/op",
        # Its hand-back poll: the parked tool asks whether the person let go.
        "/api/browser/handback",
        # Its quick-ask poll: the parked ``ask`` op asks whether the person answered.
        # Only an outcome word comes back; the answer itself is the owner's route.
        "/api/browser/ask/poll",
        # The forwarding leg of a tool an installed app declares in its manifest
        # (``apps.app_agent_tools``): the ``kirocrew-core`` server posts the call, the
        # handler re-asserts ``internal_auth`` and hands it to the declaring app's own
        # route. One fixed core path for every app, so no app route is admitted here.
        "/api/app-tools/call",
        # An app tool's request for an owner action (``handlers/owner_actions.py``):
        # posted by the ``kirocrew-core`` server with the calling chat's verified key.
        # MCP-only, no browser caller; the handler re-asserts ``internal_auth``.
        "/api/owner-actions/agent/request",
        # The ``app_store_search`` tool's read of the store listing; no browser page
        # calls it (the store reads ``/api/apps/registry``). A loopback cookie still
        # reaches it, as it does every strict path, and sees the same rows there.
        "/api/app-store/search",
        # Its listing twin: the ``kirocrew-core`` server reads the third-party tools
        # the owner approved, which the session sandbox cannot read itself.
        "/api/app-tools/list",
        # External terminal grant redemption. Its only caller is the desktop
        # shell's main process, loopback + internal-secret; the browser holds
        # the grant but must never redeem it, so
        # STRICT (not mixed). The handler re-asserts ``internal_auth`` and
        # loopback because a ``local_only=False`` deployment reclassifies strict
        # paths as mixed.
        "/api/terminal/external-grant",
        # Computer use: the ``kirocrew-computer`` stdio shim's forwarding leg.
        # STRICT (not mixed): no browser calls it, and it is the entry point to
        # accessibility reads and input synthesis into the operator's real
        # applications — the one API surface where a cookie fall-through would be
        # a genuinely new attack path rather than a convenience. The Settings pair
        # (``/api/computer-use/config``) is deliberately NOT here: it is browser-
        # called and cookie-authed. Note the prefix-matching in
        # ``token_auth.middleware`` treats ``/api/computer-use/invoke/...`` as
        # strict too, which is correct — nothing else lives under it.
        "/api/computer-use/invoke",
        # Mediated-secret egress. The only legitimate caller is the in-sandbox
        # ``kirocrew-secrets`` MCP subprocess over loopback with the internal
        # secret; no browser ever posts to these, and keeping them strict means a
        # dashboard cookie cannot reach the handler that resolves a vault secret
        # and performs a credential-bearing egress.
        "/api/mediated-secret-capability",
        "/api/mediated-secret-request",
        # Crew-owned Connection proxy: its only caller is the in-session stdio
        # bridge over the Unix socket, which adds no token; the gateway injects it.
        "/api/connection-proxy",
        # The ``aws_access`` tool's gateway leg (``aws_vend.access``). MCP-only: it
        # marks an AWS identity confirmed for the caller's attested session, so a
        # dashboard cookie must not reach it. No browser caller.
        "/api/aws-access",
        # The ``permissions`` tool's gateway leg (``slack.permission_cards``). MCP-only:
        # it posts a role or permission card for the caller's attested session, so a
        # dashboard cookie must not reach it. No browser caller.
        "/api/slack/permissions",
        # The schedule tools' gateway leg. MCP-only: it acts for the caller's
        # attested session. No browser caller.
        "/api/automation",
        # The ``pinned_memory`` tool's gateway leg. MCP-only: it changes the
        # pinned memory of the caller's attested session. No browser caller.
        "/api/pinned-memory",
        # The ``memory_rate`` tool's gateway leg. MCP-only: it writes a verdict on a
        # memory of the caller's own store, and the dashboard never rates. No
        # browser caller.
        "/api/memory/rate",
        # The ``submit_result`` tool's gateway leg: it keeps the result of the
        # caller's own ``json_schema`` turn (``handlers/crew_api_turn_result.py``).
        # MCP-only, for the attested session. No browser caller.
        "/api/crew-api/turn-result",
        # The desktop agent's session tools (``sessions_overview``, ``sessions_find``,
        # ``open_in_app``; ``handlers/desktop_agent_sessions_routes.py``). MCP-only, for
        # a desktop agent chat's attested session. No browser caller.
        "/api/desktop-agent-sessions",
        # The desktop agent's drawing tools (``screen_draw``, ``screen_clear``;
        # ``handlers/desktop_agent_screen_routes.py``). MCP-only, for a desktop agent
        # chat's attested session. No browser caller.
        "/api/desktop-agent-screen",
        # Whether this gateway holds a record of a remote credential: the tool servers
        # ask before a call that names no session starts work (``remote_turn.py``).
        # MCP-only; the handler re-asserts ``internal_auth``. No browser caller.
        "/api/crew-api/remote-credential-record",
        # Computer use: the live-view frame ingress. STRICT for the same
        # reason as ``invoke`` — its body is a frame of the operator's own desktop
        # and its only caller is this gateway's own capture thread, so no browser
        # ever posts to it. The handler re-asserts loopback itself because a
        # ``local_only=False`` deployment reclassifies strict paths as mixed.
        "/api/computer-use/frame",
        "/api/session-keepalive",
        # Session search's Chinese dictionary words for mcp-core (the gateway
        # holds the host's one copy). MCP-only, no browser caller. The handler
        # re-asserts loopback AND ``internal_auth`` itself, because a missing
        # header falls through to cookie auth and a ``local_only=False``
        # deployment reclassifies strict paths as mixed.
        "/api/search/segment",
        # Blocking MCP ask_question: open / wait / withdraw. STRICT for the same
        # reason as the keepalive above -- the only caller is the tool in an MCP
        # subprocess, and the card is addressed by the attested X-Session-Key,
        # which a browser bearer must not be able to assert. Its own prefix so
        # the browser half of /api/ask-question is not swept in by the
        # prefix-matched strict check.
        "/api/agent-ask",
        # Decision cards: open / withdraw. STRICT for the same reason: the only
        # caller is a Bot's tool in an MCP subprocess, and the card goes to the
        # attested X-Session-Key's own thread. Its own prefix, so the browser's
        # /api/decision-cards reads stay on cookie auth.
        "/api/agent-decision",
        # Session directives: the provider-neutral leg of the directive
        # protocol. STRICT for the same reasons as its sibling above — the
        # only legitimate caller is a Kiro Crew directive tool in an MCP
        # subprocess, and the route's whole point is that the payload arrives
        # somewhere the model's tool result is not trusted. A cookie
        # fall-through would let a browser bearer park a directive against a
        # session it merely has a tab on, bypassing the unix-socket peer check
        # that makes the declared X-Session-Key trustworthy.
        "/api/session-directive",
        # Slack code-channel tools: the gateway leg of the code_channel_* MCP
        # tools. STRICT for the session-directive reason above: the caller is an
        # MCP subprocess, and the channel acted on is derived from the attested
        # X-Session-Key, which a browser bearer must not be able to assert.
        "/api/slack/code-channel/tool",
        # In-app update approval (RFC OQ7 step-up). STRICT: its only legitimate
        # caller is `kirocrew update approve` on the gateway host presenting the
        # nonce from the data home's `update-approval` directory, which every agent
        # sandbox masks, plus X-Internal-Secret; no browser ever posts to it —
        # the SPA can only ARM. Keeping it off the cookie fall-through means a
        # dashboard bearer cannot even reach the handler whose refusal is the
        # boundary, and the handler re-asserts host-locality itself because a
        # local_only=False deployment reclassifies strict paths as mixed.
        "/api/update/approve",
        # The idle check before a restart. STRICT: its only caller is
        # `kirocrew restart --when-idle` on the gateway host with the local
        # secret; no browser posts to it. The handler re-asserts host locality.
        "/api/restart/when-idle",
        "/api/session-tool-policy",
        # NOTE: "/api/hooks/agent" is deliberately NOT here. It is an inbound
        # webhook for EXTERNAL callers (CI runners, review bots) that hold no
        # dashboard cookie and no gateway IPC secret, so a strict-internal entry
        # denies every real caller with 403 before the handler's own bearer check
        # can run, leaving the webhook token layer unreachable. It lives in
        # token_auth._BYPASS_EXACT_METHODS, scoped to POST, alongside the
        # /api/messaging/teams precedent: a self-authenticating external webhook
        # whose handler (api_hooks_agent -> _verify_hook_token) is the sole auth
        # gate. The POST scope matters — PUT/DELETE on that same literal path
        # match the {hook_id} wildcard of the dashboard-authed CRUD routes.
        "/api/outbox/notify",
        "/api/notifications/agent",  # MCP-only (send_notification tool); no browser caller
        "/api/slack/upload-file",
        "/api/channel/upload-file",
        "/api/slack/pins",
        "/api/slack/reactions",
        "/api/slack-profile",  # MCP-only (slack_profile tool); no browser caller
        "/api/slack-history",  # MCP-only (read_slack_history tool); no browser caller
        "/api/sessions/summarize",  # MCP-only (list_sessions summarize leg); internal-secret, no browser caller
        # MCP-only: the three conversation tools ask it before a transcript read
        # (dashboard/shared_turn.py). No browser caller.
        "/api/sessions/history-access",
        # MCP-only crew-scoped session reads (crew= scope on search_chat_history
        # / list_sessions / get_chat_session). Prefix matching covers
        # "/api/crew-sessions/search|list|read". No browser caller — the
        # dashboard's own federated read is the owner-guarded
        # "/api/instances/search-sessions". Without this entry the tools'
        # internal-secret calls fall through to cookie auth and are refused.
        "/api/crew-sessions",
        # MCP-only (session_ledger_read / session_ledger_record tools); no
        # browser caller. Prefix matching covers "/api/session-ledger/record".
        # Without this entry the tools' internal-secret calls fall through to
        # cookie auth and are refused before the handler's own session
        # recognition can run.
        "/api/session-ledger",
        # MCP-only (the three resource-subscription tools) and the
        # `kirocrew resource-subs` CLI; no browser caller. Prefix matching covers
        # "/remove" and "/operator". Without this entry the internal-secret calls
        # fall through to cookie auth and are refused before the handler's own
        # session recognition can run.
        "/api/resource-subscriptions",
        # MCP-only: the ``webhook_connection`` tool. A browser owner uses
        # /api/webhooks/tokens.
        "/api/webhook-connections",
        # MCP-only (the four kirocrew-work tools); no browser caller. Prefix
        # matching covers "/record", "/brief" and "/report". Without this entry
        # the tools' internal-secret calls fall through to cookie auth and are
        # refused before the handler's own session recognition can run.
        "/api/work-ledger",
        # MCP-only (the three kirocrew-crew-log read tools); no browser caller.
        # Prefix matching covers "/sessions", "/resolve" and every "/units/..."
        # sub-route. STRICT, not mixed, for the reason the session-control block
        # below gives: these read ANOTHER live session's recorded history, so a
        # forwarded browser must be hard-denied rather than fall through to a
        # cookie. Strict membership is NOT the whole gate -- a loopback request
        # with no secret header still reaches the handler through cookie auth --
        # so handlers/crew_log.py refuses a cookie-authed caller itself, and the
        # browser reads its own log through the cookie-only
        # "/api/sessions/{id}/crew-log" pair this entry does not cover.
        "/api/crew-log",
        # MCP-only (the five kirocrew-debug read tools); no browser caller at all.
        # Prefix matching covers "/gateway", "/refusals", "/threads", "/processes"
        # and "/snapshots". STRICT, not mixed, and the argument is stronger than the
        # crew log's: four of the five reads are HOST-WIDE (the interpreter's
        # threads, every process in the family, the recorded host series), so a
        # forwarded browser must be hard-denied rather than fall through to a
        # cookie. Strict membership is NOT the whole gate -- a loopback request with
        # no secret header still reaches the handler through cookie auth -- so
        # handlers/debug.py refuses a cookie-authed caller itself. Unlike the crew
        # log there is no cookie-only door to send it to: the dashboard has no debug
        # panel, so a browser has no door here.
        "/api/debug",
        # MCP-only (panel_publish / panel_templates tools); no browser caller --
        # the drawer READS through "/api/members/{slug}/panel", which is
        # registered by the same module a few lines below and deliberately NOT
        # under this prefix so it keeps cookie auth. Prefix matching covers both
        # "/api/agent-panel/publish" and "/api/agent-panel/templates". Same
        # wiring class as the ledger above: without this entry the
        # internal-secret call falls through to cookie auth and every publish
        # fails with 403.
        "/api/agent-panel",
        # MCP-only (the four kirocrew-guide tools); no browser caller. Prefix
        # matching covers "/actions", "/start", "/status" and "/cancel". STRICT:
        # the caller's slot is derived from the X-Session-Key this secret backs,
        # so a cookie fall-through would let a browser name any session as the one
        # offering the guide. The browser half ("/api/guide/pending", "/claim",
        # ...) is deliberately NOT under this prefix and stays on cookie auth.
        "/api/guide/agent",
        # MCP-only (the list_change_kinds / propose_change / get_change_status tools); no browser
        # caller. Prefix matching covers "/kinds", "/propose" and "/status".
        # STRICT for the same reason as the guide: the card's slot is derived from
        # the X-Session-Key this secret backs. The browser half ("/api/cards/pending",
        # "/api/cards/{id}/preview|cancel|dismiss") is deliberately NOT under this
        # prefix and stays on owner-only cookie auth; applying a card happens only
        # on the existing settings routes, through the card hook.
        "/api/cards/agent",
        # MCP-only (the kirocrew-mate update_self / set_* tools); no browser
        # caller. STRICT for the same reason as the guide and the cards: the
        # crewmate acted on is derived from the X-Session-Key this secret backs,
        # so a cookie fall-through would let a browser change any crewmate as
        # itself. The undo ("/api/members/{slug}/self-changes/{id}/undo") is the
        # user's click and stays on owner-only cookie auth, off this prefix.
        "/api/member/self",
        # MCP-only (knowledge_add_document tool); no browser caller — the
        # dashboard ingests via its own cookie-authed knowledge routes. Same
        # wiring class as "/api/notifications/agent" above.
        "/api/knowledge/agent-document",
        # The knowledge tools' reader scope and a bot's removal of its own
        # source. MCP-only; each handler re-asserts ``internal_auth`` and reads
        # the caller's bot from its session, never from the request.
        "/api/knowledge/agent-scope",
        "/api/knowledge/agent-remove-source",
        "/api/mcp/servers",
        # Session control -- the three routes behind the session_create /
        # session_stop / session_read_message MCP tools.
        # STRICT, not mixed: no browser calls them, and they are the entry point
        # to opening, stopping, and reading ANOTHER live conversation. A cookie
        # fall-through there would be a new authorization path, not a
        # convenience.
        #
        # Every route registered under /api/session-control MUST appear here.
        # An unlisted path falls through to the general branch, which honors only
        # cookie/query tokens, so the MCP caller's X-Internal-Secret is ignored
        # and the handler's own internal_auth re-assert then refuses it -- the
        # tool is unreachable in production while handler-level tests still pass.
        "/api/session-control/create",
        "/api/session-control/fork",
        "/api/session-control/stop",
        "/api/session-control/end-wait",
        "/api/session-control/retry",
        "/api/session-control/continue",
        "/api/session-control/set-model",
        "/api/session-control/set-color",
        "/api/session-control/set-note",
        "/api/session-control/reload",
        "/api/session-control/rename",
        "/api/session-control/generate-title",
        "/api/session-control/close",
        "/api/session-control/revive",
        "/api/session-control/history",
        "/api/session-control/send",
        "/api/session-control/broadcast",
        "/api/session-control/status",
        "/api/session-control/adopt",
        "/api/session-control/handoff",
        "/api/session-control/release",
        "/api/session-control/read",
        "/api/session-control/summary",
        "/api/session-control/queue",
        "/api/session-control/crews",
        "/api/session-control/worker-capabilities",
        "/api/session-control/run-queued",
        # MCP-only structured monitor inspection. The caller selects its
        # session identity through X-Session-Key, so cookie authentication can
        # never authorize this leaf.
        "/api/autonudge/session-monitor",
    }
    # A shipped built-in app's own agent-facing routes, declared in its host grants
    # (``strict_internal_paths``): leaf paths under that app's own namespace. The seam
    # refuses any path outside it, so a built-in cannot claim a core route or another
    # app's; each entry still admits its children here, so a row names leaf verbs only.
    # The middleware chains read this set again through ``_strict_internal_api_paths``
    # once the boot's adoption pass has run, for a pin row's frozen grants.
    | _builtin_strict_internal_paths()
)


#: Statuses the deny-audit boundary treats as a permission decision. Deliberately
#: not "any 4xx": a 404 from routing and a 302 from host canonicalization are
#: outcomes, not refusals. Nothing raises 401 today (``token_auth_middleware``
#: RETURNS its 401/403 and audits each itself), but a barrier that raises one is
#: the same class of event as a raised 403, so it is covered by position too.
_PRE_AUDIT_DENY_STATUSES = frozenset({401, 403})


#: Suffix appended to an audited identity that reached the gateway THROUGH a
#: proxy rather than from the client itself. ``<name>_via_proxy`` means a
#: forwarder presented it.
#:
#: Read provenance from ``metadata["forwarded"]`` (``True`` / ``False``), not
#: from this suffix. Every ``api_access`` row written while a request is being
#: served records it: the auth and audit layers pass it explicitly, and a
#: handler's own row takes the verdict the deny-audit boundary binds for the
#: request (``kiro_crew.sel_request_provenance``). It means the same thing
#: whichever of them wrote the row. A row with no ``forwarded`` key has no
#: provenance recorded (one written outside any request, or by a background task
#: after its request ended), which is never "made directly". The suffix is kept,
#: unchanged, so existing readers and queries keyed on it keep matching.
_VIA_PROXY_SUFFIX = "_via_proxy"


#: Methods the CSRF barrier skips. A safe method does not mutate state, and
#: GET-based exfiltration is covered by the Host barrier above, which runs on
#: every method.
_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# Mixed internal API paths — called by BOTH internal processes (loopback +
# ``X-Internal-Secret``) AND the browser (cookie auth), e.g. ``/api/spawn``
# polled by DCV/SSH-forwarded browsers. On non-loopback they perform explicit
# cookie validation (deny-by-default) rather than hard-denying, so forwarded
# browsers don't trip false "session expired" banners. Prefix-matched:
# ``path == p or path.startswith(p + "/")``. Shared by both entrypoints.
_MIXED_INTERNAL_API_PATHS = frozenset(
    {
        # Called by MCP (loopback + secret) AND browser polling
        # (DCV/SSH-forwarded cookie auth).  See token_auth.py.
        "/api/spawn",
        # The update step-up's arm record: POST (arm), GET (status), DELETE
        # (decline). Two callers, two credentials: the About panel polls it with
        # a cookie, and an agent asking for an app update presents
        # X-Internal-Secret. EXACT path — a sibling of the STRICT
        # `/api/update/approve`, never its prefix: token_auth matches `p` or
        # `p + "/"`, so `/api/update` here would turn a host-only approval into
        # a cookie-reachable one. An X-Internal-Secret arm grants nothing (the
        # record carries no nonce and no endpoint installs from it), so a mixed
        # admission widens nothing: only the dashboard owner's own session gets
        # the one-click install (`updates_step_up._one_click_hold`).
        "/api/update/arm",
        "/api/chat",
        "/api/lessons",
        # MCP recall still requires the handler's protected member/session proof.
        "/api/memory/recall",
        # The terminal memory-provider conformance kit. With the internal secret
        # the handler runs only the read-only checks; the owner's browser runs all.
        "/api/memory/provider/conformance",
        "/api/crons",  # CLI cron trigger; prefix covers all sub-routes (consistent with spawn/taskrunner)
        # The cron_add/cron_update MCP tools resolve-or-create Schedule-page
        # folders via X-Internal-Secret. Same trap as "/api/artifact-folders"
        # below: token_auth prefix-matching is (path == p or
        # path.startswith(p + "/")), so "/api/cron-folders" is NOT covered by
        # the "/api/crons" entry above — without this entry those MCP calls
        # fall through to cookie auth and fail with "Token required".
        "/api/cron-folders",
        # The model picker's read-only list (GET only) and ``kirocrew models``,
        # which sends X-Internal-Secret after proving the gateway peer.
        "/api/models",
        "/api/taskrunner",
        "/api/artifacts",
        # The sandboxed MCP server's Bedrock remote leg: consent must be
        # evaluated in the gateway process (the sandbox pins the consent
        # file's inode, so a withdrawal is invisible in-sandbox).
        "/api/knowledge/remote-search",
        # The 5 artifact_folder_* MCP tools authenticate via X-Internal-Secret.
        # token_auth prefix-matching is (path == p or path.startswith(p + "/")),
        # so "/api/artifact-folders" is NOT covered by the "/api/artifacts"
        # entry above — without this entry those MCP calls fall through to
        # cookie auth and fail with "Token required".
        "/api/artifact-folders",
        # Provider-routed remote-artifact browse/clone/fork. Same auth model
        # as "/api/artifacts": browser cookie auth + internal-secret callers;
        # prefix covers every /api/remote-artifacts/{provider}/... sub-route.
        "/api/remote-artifacts",
        "/api/workflows",  # DW engine: MCP tools + Workflows tab polling
        "/api/deploy",  # MCP deploy_artifact tool — server enforces preview-only (confirm/override_scan stripped for internal-secret callers)
        # Registry skill discovery — the READ leg only, for the
        # ``skill_discover`` / ``skill_fetch`` MCP tools. The Skills page calls
        # the same two routes with cookie auth, hence mixed rather than strict.
        #
        # Prefix-matching (path == p or startswith(p + "/")) means the first
        # entry ALSO admits ``/api/skills/-/discover/install`` — a WRITE that
        # fetches third-party files and writes them into the skills dir. That is
        # closed off at the handler instead: ``api_skills_discover_install``
        # refuses an internal-secret caller outright (see its ``internal_auth``
        # guard), so installation stays a deliberate human action in the
        # dashboard. Do not remove that guard to add an install MCP tool without
        # re-reviewing this admission.
        "/api/skills/-/discover",
        # Redundant under the prefix match above, kept explicit so a reader of
        # this list sees both routes the MCP tools actually call.
        "/api/skills/-/discover/preview",
        "/v1/chat/completions",  # OpenAI-compat API
    }
)
