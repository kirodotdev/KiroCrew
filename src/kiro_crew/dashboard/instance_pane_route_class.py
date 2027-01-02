"""Which remote routes a relayed pane may reach -- a positive allowlist by
classification, not a denylist.

The relay forwards each pane request on the hub's manager-held remote session,
which outlives the 15-minute capability. So a route that MINTS a credential (a
login link, a QR, a token, a new remote session) must never be reachable through a
capability: its minted credential would outlive the capability's expiry, peer pin
and forward-generation bounds. A denylist of such routes was rejected in review --
a new minting route added to the remote would inherit the manager credential until
someone extended the list.

Instead every route carries a CLASS, and the default is DENY:

* ``ALLOW`` -- the surface a pane legitimately reads and writes: the SPA shell and
  its relative assets, the read/stream APIs the pane uses, and the WebSocket.
* ``DENY_CREDENTIAL`` -- a route that mints or returns a credential or opens a
  session. Named so the refusal audit says why, and so a test can assert the set
  is non-empty and every member is a real route.
* ``DENY_OTHER`` -- every other route, and anything not classified at all.

:func:`classify` resolves an incoming forward path to the matching registered
route and returns its class; an unresolved or unclassified path is ``DENY_OTHER``.
The hub and the remote run the same ``kiro_crew`` code, so the hub's own router is
the authority for what routes exist and what shape each has. ``test_pane_route_
class.py`` pins the table against the live router: a route the router serves that
is in neither ALLOW nor DENY_CREDENTIAL fails the test, so a new route -- minting
or not -- cannot be relayed until a human classifies it (and until then it is
denied at runtime, the safe direction).
"""

from __future__ import annotations

import posixpath
import re
from enum import Enum
from typing import Any
from urllib.parse import unquote

from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES


class PaneRouteClass(Enum):
    ALLOW = "allow"
    DENY_CREDENTIAL = "deny-credential"
    DENY_OTHER = "deny-other"


#: The pane's forwarded surface, as ``(METHOD, canonical)`` the hub's router reports.
#: ``*`` matches any method the relay forwards. Canonical patterns use aiohttp's
#: ``{name}`` / ``{name:regex}`` tokens exactly as the router stores them.
#:
#: Derived from RFC ``rfc-remote-crew-pane-relay`` section 6.2 -- what the dashboard
#: SPA fetches when it runs as a pane: the shell page, its hashed assets, the
#: read/stream APIs and the WebSocket. A pane is a full dashboard, so the API surface
#: is broad; the credential-minting routes are carved into ``DENY_CREDENTIAL`` below
#: and are NOT in this set.
#:
#: The static shell/asset/WebSocket surface a pane needs, which is not under
#: ``/api`` and so is not in the SPA-derived ``/api`` set below. The SPA shell page
#: and its client-side router paths all resolve through the catch-all name route.
_ALLOW_SHELL: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/"),
        ("GET", "/{name}"),
        ("GET", "/assets/{tail}"),
        ("GET", "/sprites/{tail}"),
        ("GET", "/fonts/{tail}"),
        ("GET", "/vendor/{tail}"),
        ("GET", "/app-assets/{tail}"),
        # The dashboard WebSockets a pane opens (not under the SPA's /api fetch
        # scrape, since a WebSocket is constructed, not fetched).
        ("GET", "/api/ws"),
        ("GET", "/api/ws/stt"),
        # DOM / navigation URLs the SPA loads but does NOT reach through a `fetch`
        # call site, so the SPA-call-site derivation misses them. Each SERVES
        # content the pane renders (a stashed document in an iframe, a stashed
        # download, a theme's CSS/image assets), never mints a credential:
        #  - the sandbox-doc and artifact-download tokens are per-document,
        #    in-memory, 15-minute VIEW tokens the pane itself created through the
        #    ALLOW'd POST, scoped to that one stashed doc (read-only), not a durable
        #    credential that outlives the pane;
        #  - the theme asset/overlay/topbar GETs serve CSS and images;
        #  - /api/theme/boot returns display preferences the shell reads at boot.
        # Without these the pane renders artifact/widget previews, downloads and
        # custom themes as relay 404s.
        ("GET", "/sandbox-doc/{doc_id}/{token}"),
        ("GET", "/api/artifact-downloads/{doc_id}"),
        # The file-preview read a pane opens (usePanelDocumentActions.openFile ->
        # fetchFileRead -> /api/file-read); it serves file content the pane renders.
        ("GET", "/api/file-read"),
        # The pane's setup gate reads this on every mount (DashboardBootstrap ->
        # KiroPrerequisiteGate -> useKiroPrerequisite); without it the gate shows
        # its setup-status error screen. The route is a status read, no credential.
        ("GET", "/api/kiro-prerequisite"),
        # Sending a message from the pane's composer (api.sendChat). The remote
        # authenticates it with the manager-held session exactly as it does any
        # relayed write; the message body carries no credential.
        ("POST", "/api/chat"),
        # Stopping the turn the composer started, and answering the tool
        # approvals that turn raises (api.stopChatSlot, api.approveChatSlot,
        # the crew-worker and channel-agent approve, and resolveApproval). Each
        # acts on one in-flight turn of the remote and returns no credential.
        ("POST", "/api/chat/slots/{slot}/stop"),
        ("POST", "/api/chat/slots/{slot}/approve"),
        ("POST", "/api/chat/slots/{slot}/crew-workers/{worker}/approve"),
        ("POST", "/api/approvals/{id}/{action}"),
        ("POST", "/api/channels/{id}/agents/{aid}/approve"),
        # An installed app's static UI bundle and art, which the SPA loads by
        # URL (`importAppBundle`, an <img>), not through a `fetch` call site.
        # Static files only: the app's own backend (`/apps/{name}/api/...`)
        # stays denied.
        ("GET", "/apps/{name}/ui/{path}"),
        ("GET", "/apps/{name}/art/{path}"),
        # Media and icons the SPA and its shell load by URL: a downloaded
        # feature clip and its poster (`<video>`, `<img>`), the shell's icon.
        ("GET", "/feature-videos/{release}/{name}"),
        ("GET", "/logo.png"),
        ("GET", "/favicon.ico"),
        ("GET", "/api/theme/{slug}/assets/{path}"),
        ("GET", "/api/theme/{slug}/overlay/{id}"),
        ("GET", "/api/theme/{slug}/topbar/{mode}"),
        ("GET", "/api/theme/boot"),
    }
)

#: Routes that mint, return, or manage a credential, secret, invite, OAuth grant
#: or session. Reached through a capability, each would hand the holder access
#: PAST the capability's 15-minute / peer / generation bounds -- a minted hook
#: bearer, a returned secret value, an SSM/Tailscale invite, or an OAuth token all
#: outlive the pane. So none may be relayed, even though the SPA calls them: the
#: pane is a dashboard, but a RELAYED pane is a capability holder, not the owner.
#:
#: This set is checked BEFORE ``_ALLOW`` in :func:`classify`, and the pinning test
#: asserts the two sets are DISJOINT, so a credential route can never sit in both.
#: ``{id}`` etc. are the router's own token names. Grouped by subsystem so a new
#: minting route lands beside its siblings when a human classifies it.
_DENY_LISTED: frozenset[tuple[str, str]] = frozenset(
    {
        # Entry grants (crew_api_entry_grants): making one answers its client
        # secret, and the exchange answers an access token.
        ("POST", "/v1/crew/owner/grants"),
        ("POST", "/v1/crew/token"),
        # Inbound webhooks (crew_api_inbound_webhooks), as /api/webhooks/tokens below.
        ("POST", "/v1/crew/inbound-webhooks"),
        ("POST", "/v1/crew/inbound-webhooks/{webhook_id}/rotate"),
        ("DELETE", "/v1/crew/inbound-webhooks/{webhook_id}"),
        # The embed page (crew_api_embed): sign-in answers a one-time code and the
        # session exchange answers the embed credential.
        ("POST", "/embed/sign-in"),
        ("POST", "/embed/session"),
        # The remote terminal: both routes start an unsandboxed shell on the
        # remote host, and a shell can run the remote's own token mint as a
        # verified local process, which hands back an owner credential that
        # outlives the capability. A relayed pane has no terminal.
        ("GET", "/api/ws/terminal/{session_id}"),
        ("POST", "/api/terminal/external"),
        # The same escalation without the terminal: a route that defines,
        # installs or starts a process the remote runs outside the agent's tool
        # gate. Such a process can read the remote's local secret and call its
        # token mint as a verified local process. Turning an existing definition
        # on or off defines nothing new and stays in ALLOW.
        #  - MCP servers: a custom definition, applying or installing one, a
        #    gateway launch, and an agent spec's MCP additions.
        ("POST", "/api/mcp/custom"),
        ("PUT", "/api/mcp/custom/{name}"),
        ("POST", "/api/mcp/apply"),
        ("POST", "/api/mcp/discover/install"),
        ("POST", "/api/mcp-gateway/servers/launch"),
        ("POST", "/api/capability/mcp/install"),
        ("POST", "/api/agents/detail/{name}/mcp-additions"),
        #  - agent specs and plugins, which carry MCP servers and hooks.
        ("POST", "/api/agents"),
        ("PUT", "/api/agents"),
        ("PUT", "/api/agents/{name}"),
        ("PATCH", "/api/agents/detail/{name}"),
        ("POST", "/api/agents/templates"),
        ("PUT", "/api/agent/config"),
        ("POST", "/api/capability/agents/install"),
        ("POST", "/api/capability/plugins/sync"),
        #  - script hooks, and running one.
        ("POST", "/api/hooks"),
        ("PUT", "/api/hooks/{hook_id}"),
        ("POST", "/api/hooks/{hook_id}/test"),
        #  - cron jobs, which may run a command or a script.
        ("POST", "/api/crons"),
        ("PATCH", "/api/crons/{job_id}"),
        #  - apps, whose backend runs on the remote, and the registries they
        #    install from.
        ("POST", "/api/apps/install"),
        ("POST", "/api/apps/import-plugin"),
        ("POST", "/api/apps/market/install"),
        ("POST", "/api/apps/market/install/confirm"),
        ("POST", "/api/apps/registry/install"),
        ("POST", "/api/apps/registry/install-stream"),
        ("POST", "/api/apps/{name}/update"),
        ("POST", "/api/apps/{name}/enable"),
        ("PUT", "/api/apps/market/registries"),
        ("PUT", "/api/apps/registries"),
        ("POST", "/api/security/trusted-registries"),
        #  - downloaded runtimes.
        ("POST", "/api/kas-bundle/install"),
        ("POST", "/api/browser/install"),
        ("POST", "/api/strands-python-env/install"),
        ("POST", "/api/feishu/sdk/install"),
        # Reads that return stored script-hook commands, or a cron job's script
        # body, as stored: no credential scan runs on them.
        ("GET", "/api/hooks"),
        ("GET", "/api/kiro-hooks"),
        ("GET", "/api/crons/{job_id}/script"),
        # A chat environment's workspace browser returns file bytes unscanned.
        ("GET", "/api/chat/slots/{slot}/environment/browse"),
        # Raw file bytes with no credential scan (owner-only on the remote), and
        # the switch that turns credential redaction off for the file reads the
        # pane does reach: either would hand a project file's live credential to
        # a capability holder.
        ("GET", "/api/file-download"),
        # A deck's raw bytes for the owner's browser to draw. Its text screen
        # matches what a drawn slide can show, not every byte of the package, so
        # a relayed pane never reaches it and draws through the LibreOffice route.
        ("GET", "/api/file-office-deck"),
        ("PUT", "/api/security/credential-redaction"),
        # The installed agent config, returned with its MCP servers' env and
        # headers as stored (only OAuth client secrets are masked).
        ("GET", "/api/agent/config"),
        # Reads that return MCP server definitions or agent specs with their
        # command arguments and URLs as stored (only env and headers are
        # masked), and the portability export, which copies workspace files and
        # agent templates unredacted. Any of them can carry a service token.
        ("GET", "/api/mcp"),
        ("GET", "/api/mcp/custom/{name}"),
        ("GET", "/api/mcp/probe"),
        ("POST", "/api/mcp/probe"),
        ("POST", "/api/mcp/probe/{name}"),
        ("GET", "/api/agents/detail/{name}"),
        ("GET", "/api/portability/export"),
        # Mobile / instance session and token mints (the original set).
        ("POST", "/api/auth/mobile-link"),
        ("POST", "/api/tailnet/mobile/qr"),
        # Whether a sign-in link has been opened. Its body is the link itself, and
        # a pane cannot mint one, so it has none of its own to ask about.
        ("POST", "/api/auth/mobile-link/status"),
        ("POST", "/api/instances/{id}/connect"),
        ("POST", "/api/instances/{id}/refresh-token"),
        ("POST", "/api/instances/{id}/embed-token"),
        # Connection token mint: both the POST that mints and the GET that returns
        # the minted token's state, plus the pre-mint.
        ("POST", "/api/connections/mint"),
        ("GET", "/api/connections/mint"),
        ("POST", "/api/connections/premint"),
        # OAuth client registration (returns/holds a client secret).
        ("PUT", "/api/connections/oauth-clients/{slug}"),
        ("DELETE", "/api/connections/oauth-clients/{slug}"),
        # A personal access token a card connects with (takes a token, returns none).
        ("POST", "/api/connections/{slug}/access-token"),
        ("DELETE", "/api/connections/{slug}/access-token"),
        # OAuth grant relays.
        ("POST", "/api/mcp/oauth/relay"),
        ("POST", "/api/wakatime/oauth/authorize"),
        # Secret store: list/usage RETURN secret metadata and values, POST CREATES
        # one, DELETE manages them. The whole surface is owner-only.
        ("GET", "/api/secrets"),
        ("GET", "/api/secrets/usage"),
        ("POST", "/api/secrets"),
        ("DELETE", "/api/secrets/{name}"),
        # An MCP server's OAuth client secret: saving one writes it to the
        # secret store, clearing one removes it.
        ("POST", "/api/mcp/client-secret"),
        ("POST", "/api/mcp/client-secret/clear"),
        # The MCP store's sources: a write takes the source's key and decides where
        # installable servers come from, and the list names an organization's hosts.
        ("GET", "/api/mcp/sources"),
        ("POST", "/api/mcp/sources"),
        ("PATCH", "/api/mcp/sources/{id}"),
        ("DELETE", "/api/mcp/sources/{id}"),
        # Webhook bearer + signing secret.
        ("POST", "/api/webhooks/tokens"),
        ("PATCH", "/api/webhooks/tokens/{token_id}"),
        ("DELETE", "/api/webhooks/tokens/{token_id}"),
        ("POST", "/api/webhooks/tokens/{token_id}/rotate"),
        # Event watches: one can hold a command the instance's gateway runs, and a tool
        # call to a server it holds the credentials of.
        ("GET", "/api/watches"),
        ("POST", "/api/watches"),
        ("GET", "/api/watches/tools"),
        ("POST", "/api/watches/test"),
        ("PATCH", "/api/watches/{watch_id}"),
        ("DELETE", "/api/watches/{watch_id}"),
        # Shared-crew SSM / Tailscale invites and credentials.
        ("POST", "/api/shared-crew/ssm/invites"),
        ("DELETE", "/api/shared-crew/ssm/invites/{invite_id}"),
        ("POST", "/api/shared-crew/tailscale/credential"),
        ("DELETE", "/api/shared-crew/tailscale/credential"),
        ("POST", "/api/shared-crew/tailscale/invites"),
        ("DELETE", "/api/shared-crew/tailscale/invites/{invite_id}"),
        # Channel login/pairing QR mints (the QR IS the credential to pair a
        # device). The qr/status GET only polls and carries no secret, so it stays
        # in ALLOW.
        ("POST", "/api/channels/weixin/qr/start"),
        ("POST", "/api/channels/whatsapp/qr/start"),
        # KAS sign-in: begin a device or loopback flow and poll it. The poll
        # PERSISTS the chosen account credential in the remote's vault, replacing
        # the remote identity with a credential that outlives the pane. (The
        # ``cancel`` / ``logout`` actions and the ``GET`` status reads carry no
        # mint and stay in ALLOW.)
        ("POST", "/api/kas-login/device"),
        ("POST", "/api/kas-login/loopback"),
        ("POST", "/api/kas-login/poll"),
        # Saving a KIRO_API_KEY persists a credential the remote signs in with.
        ("POST", "/api/kas-login/api-key"),
        # Saving the Kiro API key the remote's pods sign in with persists one too.
        ("POST", "/api/pods/sign-in"),
        # Defense in depth for the routes that return or establish a credential
        # the remote otherwise gates on ``is_direct_local_request`` (the relay now
        # marks its upstream request RELAYED so that gate fails closed, but these
        # are denied here too so a single missed marker cannot expose them):
        #  - the channel QR STATUS returns the live pairing credential while a
        #    device pairs (the qr/start POST is already denied above);
        #  - Slack shared-access reads the owner grant and ADDS / ENABLES members,
        #    i.e. persists owner-equivalent access that outlives the pane.
        ("GET", "/api/channels/weixin/qr/status"),
        ("GET", "/api/channels/whatsapp/qr/status"),
        ("GET", "/api/slack/shared-access"),
        ("PUT", "/api/slack/shared-access"),
        ("POST", "/api/slack/shared-access/users"),
        ("PUT", "/api/slack/shared-access/users/{user_id}"),
        ("DELETE", "/api/slack/shared-access/users/{user_id}"),
        # Slack owner claim binds a Slack user as the owner, the same
        # owner-equivalent access as shared-access; the whole surface is denied.
        ("GET", "/api/slack/owner-claim"),
        ("POST", "/api/slack/owner-claim/start"),
        ("POST", "/api/slack/owner-claim/confirm"),
        ("POST", "/api/slack/owner-claim/cancel"),
        # Reveals the ORIGINAL secret behind a redacted chat value for an
        # owner-identified caller. A relayed pane presents the manager's owner
        # session, so reaching this would hand the capability holder the raw
        # credential, outliving the pane. Denied.
        ("POST", "/api/security/redacted-value"),
        # Dashboard session rotation: mints a fresh access + refresh pair.
        ("POST", "/api/auth/refresh"),
        # Sign-ins that persist an account credential on the remote (an app
        # registry, a cloud launch). Skipping a sign-in and signing out store
        # nothing and stay in ALLOW.
        ("POST", "/api/apps/market/registries/{id}/signin"),
        ("POST", "/api/cloud/launch/{id}/signin"),
        ("POST", "/api/cloud/launch/{id}/signin/restart"),
        # Registering an external app mints its secret, or returns the stored one
        # for an app already registered.
        ("POST", "/api/apps/register"),
        # The relay viewer calls the control plane with the remote's own Kiro
        # sign-in and mints relay access tokens.
        ("GET", "/api/relay-viewer/crews"),
        ("POST", "/api/relay-viewer/browser-open"),
        ("POST", "/api/relay-viewer/crews/seen"),
        ("POST", "/api/relay-viewer/redact"),
        # The first-run memory load reads the account's Crew instances and one
        # instance's memory with the remote's own Kiro sign-in. That is the machine
        # owner's act; a capability holder must not start it or read the list.
        ("GET", "/api/memory/cloud-restore/instances"),
        # Deletes the remote's memory from its owner's Kiro account, with the
        # remote's own sign-in, and asks a crew the remote reaches to do the same.
        # The machine owner's act, never a capability holder's.
        ("POST", "/api/memory/cloud-sync/erase"),
        ("POST", "/api/instances/{id}/memory-erase"),
        # Re-sends a Tailscale invite, a sibling of the invite mint above.
        ("POST", "/api/shared-crew/tailscale/invites/{invite_id}/resend"),
        # The invite list, which carries each pending invite's own join link.
        ("GET", "/api/shared-crew/tailscale/invites"),
        # Writes a cron job's secrets, a sibling of the secret-store create.
        ("PUT", "/api/crons/{job_id}/secrets"),
        # Lets a cron job pass a deny rule: a standing grant past the owner's own
        # ceiling that would outlive the pane's capability.
        ("PUT", "/api/crons/{job_id}/deny-rules"),
        # A pane capability on the remote for a crew it reaches: a bearer secret
        # that would outlive this pane's own capability.
        ("POST", "/api/instances/{id}/pane-relay"),
        ("POST", "/api/instances/{id}/pane-relay/renew"),
        # A rebuilt MCP App render answers the app's callback secret, which stays
        # valid for the record's 24 h, past the pane's own capability. A relayed
        # pane uses a secret it was sent live; it is never handed one again.
        ("POST", "/api/mcp-apps/rebuild"),
    }
)


#: The writes a relayed pane keeps: using a chat and answering what it asks
#: (send, stop, approve, queue, title, folders and tags), the pane's own
#: notifications, guides and cards, the sandbox-document stash, and feedback.
#: Every other write the SPA makes is the owner administering the remote (a file
#: write, a setting, an install, a definition the remote later runs) and is
#: denied, so a capability holder cannot turn the pane into durable control of the
#: remote by a route nobody listed. Reads stay as derived.
_RELAYED_WRITE_SCOPES = (
    "/api/chat",
    "/api/approvals",
    "/api/ask-question",
    "/api/cards",
    "/api/guide",
    "/api/notifications",
    "/api/sandbox-doc",
    # An MCP App rendered in a chat: its message to the conversation and its tool
    # callbacks, each checked against the session and the app's callback grant.
    "/api/mcp-apps/message",
    "/api/mcp-apps/call",
    "/api/artifact-downloads",
    "/api/artifacts/{slug}/comments",
    "/api/sessions",
    # A chat's attachments and its read-aloud playback.
    "/api/upload/file",
    "/api/voice/synthesize",
    "/api/voice/cancel",
    "/api/feature-videos/feedback",
    "/api/decisions/feedback",
    # Answering a channel agent's approval request, like any other approval.
    "/api/channels/{id}/agents/{aid}/approve",
)

#: Writes inside those scopes that still administer the remote: a session's
#: environment and its setup file, importing a session from a file, moving a
#: chat's workspace or project root (the agent sandbox's scope), turning approvals
#: off for a chat or for every session, ending YOLO for every session, registering a
#: push endpoint the remote then posts to, teaching or undoing a rule for a Bot's
#: notes (it outlives the capability), and restarting the remote's sessions.
_RELAYED_WRITE_EXCLUDED: frozenset[tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/chat/slots/{slot}/environment"),
        ("PUT", "/api/chat/slots/{slot}/environment/file"),
        ("POST", "/api/chat/slots/import"),
        ("POST", "/api/chat/slots/{slot}/workspace"),
        ("POST", "/api/chat/slots/{slot}/project"),
        ("POST", "/api/chat/slots/{slot}/auto-mode"),
        ("POST", "/api/chat/slots/{slot}/approve-for-me"),
        ("POST", "/api/chat/mode"),
        ("POST", "/api/chat/all-chats-mode"),
        ("POST", "/api/chat/yolo-off"),
        ("POST", "/api/chat/yolo-scope"),
        ("POST", "/api/chat/yolo-migration-notice/dismiss"),
        ("POST", "/api/notifications/push/subscribe"),
        ("POST", "/api/notifications/feedback"),
        ("DELETE", "/api/notifications/bot-rules"),
        # Binding a chat to a Slack or other channel: the remote mirrors the chat
        # there until someone unlinks it, long after the capability lapsed.
        ("POST", "/api/chat/slots/{slot}/slack-link"),
        ("POST", "/api/chat/slots/{slot}/mirror-link"),
        ("POST", "/api/sessions/restart"),
    }
)


#: Writes outside those scopes that still only use a chat: opening a Bot's chat
#: thread, its greeting in that chat, and starting the Bot's chat afresh. The
#: Bot's definition and every other members write stay denied.
_RELAYED_WRITE_EXACT: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/members/{slug}/thread"),
        ("POST", "/api/members/{slug}/greet"),
        ("POST", "/api/members/{slug}/fresh-start"),
    }
)


def _is_relayed_write(route: tuple[str, str]) -> bool:
    """Whether *route* is a write a relayed pane keeps (reads and WebSockets are
    not writes and are never narrowed here)."""
    method, path = route
    if method in ("GET", "HEAD", "*"):
        return True
    if route in _RELAYED_WRITE_EXACT:
        return True
    if route in _RELAYED_WRITE_EXCLUDED:
        return False
    return any(path == scope or path.startswith(scope + "/") for scope in _RELAYED_WRITE_SCOPES)


#: Every derived write outside the relayed scopes. Classified with the credential
#: set so it is denied and still counts as classified.
_DENY_OWNER_WRITE: frozenset[tuple[str, str]] = frozenset(
    route for route in PANE_ALLOW_ROUTES if not _is_relayed_write(route)
)

_DENY_CREDENTIAL: frozenset[tuple[str, str]] = _DENY_LISTED | _DENY_OWNER_WRITE


#: The full ALLOW set: the shell/asset/WebSocket surface plus the ``/api`` and
#: WebSocket routes the dashboard SPA actually calls, DERIVED by matching the SPA's
#: own call sites against the live route table (``instance_pane_allow_data``,
#: generated; see ``test_pane_route_class.py``). The credential routes are
#: SUBTRACTED here so a route the SPA happens to call can never be relayable merely
#: because it is in the generated set -- ``_DENY_CREDENTIAL`` wins, and the two sets
#: are provably disjoint. Everything not in either set is deny-other (default DENY).
_ALLOW: frozenset[tuple[str, str]] = (_ALLOW_SHELL | PANE_ALLOW_ROUTES) - _DENY_CREDENTIAL


def _canonical_path(resource: Any) -> str | None:
    info = resource.get_info()
    return info.get("path") or info.get("formatter") or None


def _resource_matches(resource: Any, concrete_path: str) -> bool:
    """Whether *resource* serves *concrete_path*, using the RESOURCE'S OWN
    compiled pattern (``aiohttp``'s ``_match``), never a pattern this module
    rebuilds from the canonical string.

    Rebuilding the pattern was a defect class: a canonical with a braced regex
    quantifier (``{id:\\d{1,8}}``) does not split cleanly on ``{...}`` tokens, so a
    hand-rolled matcher mis-parsed it and could fall through to a broader ALLOW.
    aiohttp compiled the authoritative pattern when the route was registered; we
    ask it directly. A plain (static) resource has no token, so an exact-string
    compare is enough and is the cheap path.
    """
    match = getattr(resource, "_match", None)
    if callable(match):
        return match(concrete_path) is not None
    # No private matcher (a resource shape without one): fall back to exact equality
    # on the canonical. Never a reconstructed regex -- a path that does not match
    # exactly is simply not served by this resource, the safe (deny) direction.
    canonical = _canonical_path(resource)
    return canonical is not None and canonical == concrete_path


def _resolve(router: Any, method: str, concrete_path: str) -> tuple[str, str] | None:
    """The ``(METHOD, canonical)`` of the registered route that serves
    ``method concrete_path``, or ``None`` if the router serves no such route.

    Iterates the resources the same way the route census does. A static prefix
    mount carries no path/formatter and is skipped, so a bundled-asset mount is not
    treated as a route here (the pane's assets are the hashed ``/assets`` route).
    The match itself is aiohttp's own, so a braced regex quantifier in a canonical
    is read by the engine that compiled it.
    """
    for resource in router.resources():
        canonical = _canonical_path(resource)
        if not canonical or not _resource_matches(resource, concrete_path):
            continue
        for route in resource:
            if route.method in ("HEAD", "OPTIONS"):
                continue
            if route.method == method or route.method == "*":
                return (route.method, canonical)
        # The path matched but not the method: keep looking for another resource.
    return None


def classify(router: Any, method: str, concrete_path: str) -> PaneRouteClass:
    """The class of the route ``method concrete_path`` resolves to on *router*.

    Default DENY: a path that resolves to no registered route, or to one in neither
    ALLOW nor DENY_CREDENTIAL, is ``DENY_OTHER``.

    A ``HEAD`` is classified as the ``GET`` it mirrors: aiohttp auto-serves HEAD
    from a GET route and never registers HEAD separately, so a HEAD asset probe
    would otherwise resolve to nothing and be denied. Normalizing here keeps the
    allowlist keyed on GET alone.
    """
    lookup_method = "GET" if method == "HEAD" else method
    resolved = _resolve(router, lookup_method, concrete_path)
    if resolved is None:
        return PaneRouteClass.DENY_OTHER
    route_method, canonical = resolved
    # ``route_method`` is the registered method (or ``*``); ``lookup_method`` is the
    # request's, HEAD folded to GET. Both are checked so a ``*`` route and a
    # concretely-registered one classify the same.
    if (route_method, canonical) in _DENY_CREDENTIAL or (
        lookup_method,
        canonical,
    ) in _DENY_CREDENTIAL:
        return PaneRouteClass.DENY_CREDENTIAL
    if (route_method, canonical) in _ALLOW or (lookup_method, canonical) in _ALLOW:
        return PaneRouteClass.ALLOW
    return PaneRouteClass.DENY_OTHER


# ── the listed credential routes, judged with no router ──


#: Reads of the pane's own surface (each is in ``_ALLOW``) that hand back what no text
#: pass can bound: the content of a file at a path the caller names, a stored channel
#: credential's preview, an MCP server's stored env, header or argument values, and the
#: config's env maps. A relayed pane is its owner's own view and keeps them. A caller
#: that sends on an instance's owner session without being its owner
#: (``ctx.pods.api``) may not read them: :func:`is_owner_only_read`.
OWNER_ONLY_READS: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/file-read"),
        ("GET", "/api/file-raw"),
        ("GET", "/api/file-stream"),
        ("GET", "/api/file-sheet"),
        ("GET", "/api/file-office-preview"),
        ("GET", "/api/file-office-slide"),
        ("GET", "/api/file-diff"),
        ("GET", "/api/file-diff/summary"),
        ("GET", "/api/file-diff/hunks"),
        ("GET", "/api/file-diff/lines"),
        ("GET", "/api/file-diff/blob"),
        ("GET", "/api/file-watch"),
        ("GET", "/api/outbox/{filename}"),
        ("GET", "/api/skills/{name}/-/file"),
        ("GET", "/api/slack/config"),
        ("GET", "/api/discord/config"),
        ("GET", "/api/telegram/config"),
        ("GET", "/api/webex/config"),
        ("GET", "/api/wecom/config"),
        ("GET", "/api/feishu/config"),
        ("GET", "/api/webhooks"),
        ("GET", "/api/cards/pending"),
        ("GET", "/api/mcp-gateway/servers/launch"),
        ("GET", "/api/mcp-gateway/status"),
        ("GET", "/api/config/kirocrew"),
    }
)


def _loose_pattern(canonical: str) -> re.Pattern[str]:
    """*canonical* as a pattern that errs toward a match: each ``{token}`` matches any
    run of characters, slashes included, and case is ignored."""
    literals = re.split(r"\{[^{}]*\}", canonical)
    body = ".+".join(re.escape(part) for part in literals)
    return re.compile(rf"\A{body}\Z", re.IGNORECASE)


#: Listed routes whose ``{token}`` the router lets span segments (``{name:.+}``). Every
#: other token on the lists is one segment; ``test_pane_route_class`` pins both to the
#: live router.
_SPANNING_TOKEN_ROUTES = frozenset(
    {
        "/api/prompts/{name}",
        "/api/skills/{name}",
        "/api/skills/{name}/-/file",
        "/api/skills/{name}/-/tree",
        "/api/steering/{key}",
    }
)


def _routed_pattern(canonical: str) -> re.Pattern[str]:
    """*canonical* as the pod's router matches it: case kept, each ``{token}`` one
    segment (any run of characters for a route in :data:`_SPANNING_TOKEN_ROUTES`)."""
    token = ".+" if canonical in _SPANNING_TOKEN_ROUTES else "[^{}/]+"
    literals = re.split(r"\{[^{}]*\}", canonical)
    return re.compile(r"\A" + token.join(re.escape(part) for part in literals) + r"\Z")


_Patterns = tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...]


def _loose_patterns(routes: frozenset[tuple[str, str]]) -> _Patterns:
    return tuple(
        (method, _loose_pattern(canonical), _routed_pattern(canonical))
        for method, canonical in sorted(routes)
    )


#: Reads an app's pod call (``ctx.pods.api``, ``ctx.hosts.pod_api``) is refused beside the
#: owner-only ones, each with the words its refusal says. A pod runs as its owner, so the
#: first two answer for the folders of the computer it runs on, not for the pod's own
#: data; the next five hand back the audit rows and whole exports of the pod's memory,
#: chats, knowledge and prompts. Unlike :data:`OWNER_ONLY_READS` they need not be pane
#: reads.
#:
#: The rest answer from the owner's home (prompts, skills, steering, a project folder,
#: agents), hand back a sign-in prompt, call out of the pod, or sit under a route that
#: does: a ``{token}`` matches any run of characters, so a listed route takes the live
#: routes under it, and each of those is named here too (the other reads under
#: ``/api/skills/``, a launch job's task, an answered decision card's picture).
APP_REFUSED_READS: dict[tuple[str, str], str] = {
    ("GET", "/api/browse-files"): "a listing of files on the pod's computer",
    ("GET", "/api/file-search"): "a search of file names on the pod's computer",
    ("GET", "/api/sel/events"): "the security audit log",
    ("GET", "/api/memory/history"): "the memory history",
    ("GET", "/api/chat/slots/{slot}/export"): "a chat's export",
    ("GET", "/api/chat/slots/{slot}/card-picture/{name}"): "a picture kept in a chat",
    ("GET", "/api/knowledge/export"): "the knowledge export",
    ("GET", "/api/telemetry/prompt-as-sent"): "a prompt as it was sent",
    ("GET", "/api/browse-dirs"): "a listing of folders on the pod's computer",
    ("GET", "/api/path-complete"): "a completion of file names on the pod's computer",
    ("GET", "/api/project/tree"): "a project folder's file tree",
    ("GET", "/api/project/git"): "a project folder's git state",
    ("GET", "/api/agents/catalog"): "the agent catalog",
    ("GET", "/api/prompts"): "a read of prompt files",
    ("GET", "/api/prompts/{name}"): "a read of prompt files",
    ("GET", "/api/steering"): "a read of steering files",
    ("GET", "/api/steering/{key}"): "a read of steering files",
    ("GET", "/api/chat/slots/{slot}/steering"): "a read of steering files",
    ("GET", "/api/skills"): "the skills API",
    ("GET", "/api/skills/-/audit"): "the skills API",
    ("GET", "/api/skills/-/budget"): "the skills API",
    ("GET", "/api/skills/-/trust"): "the skills API",
    ("GET", "/api/skills/-/uninstalled"): "the skills API",
    ("GET", "/api/skills/-/pending"): "the skills API",
    ("GET", "/api/skills/-/pending/{slug}"): "the skills API",
    ("GET", "/api/skills/-/discover"): "the skills API",
    ("GET", "/api/skills/-/discover/preview"): "the skills API",
    ("GET", "/api/skills/{name}/-/tree"): "the skills API",
    ("GET", "/api/skills/{name}"): "the skills API",
    ("GET", "/api/cloud/launch"): "a read of cloud launch jobs",
    ("GET", "/api/cloud/launch/{id}/task"): "a read of cloud launch jobs",
    ("GET", "/api/cloud/launch/{id}"): "a read of cloud launch jobs",
    ("GET", "/api/app-store/search"): "an app store search",
    ("GET", "/api/mcp/discover"): "an MCP server lookup",
    ("GET", "/api/update/check"): "an update check",
    ("GET", "/api/discord/intents"): "a check of the Discord bot's intents",
    ("GET", "/api/slack/manifest/status"): "the Slack app's manifest status",
    ("GET", "/api/decisions/provider"): "the list of decision model presets",
}

_LISTED_PATTERNS = _loose_patterns(_DENY_LISTED)
_OWNER_ONLY_READ_PATTERNS = _loose_patterns(OWNER_ONLY_READS)
_APP_REFUSED_READ_PATTERNS = _loose_patterns(frozenset(APP_REFUSED_READS))
_APP_REFUSED_READ_WORDS = tuple(
    (kind, _loose_patterns(frozenset({route}))) for route, kind in APP_REFUSED_READS.items()
)


def _path_forms(path: str) -> set[str]:
    """The paths a server may route *path* as: as sent and percent-decoded once and
    twice, each with backslashes read as slashes, repeated slashes merged and dot
    segments resolved. Query and fragment are dropped."""
    bare = path.split("#", 1)[0].split("?", 1)[0]
    forms: set[str] = set()
    for candidate in (bare, unquote(bare), unquote(unquote(bare))):
        flat = "/" + candidate.replace("\\", "/")
        forms.add("/" + posixpath.normpath(flat).lstrip("/"))
    return forms


def _as_routed(path: str) -> str:
    """*path* as the pod's router reads it: query and fragment dropped, percent-decoded
    once except an encoded slash or percent sign, no dot segment resolved, no slash
    merged, a backslash kept."""
    bare = path.split("#", 1)[0].split("?", 1)[0]
    return unquote(re.sub(r"%(?=2[Ff]|25)", "%25", bare))


def _may_reach(patterns: _Patterns, method: str, path: str) -> bool:
    verb = method.upper()
    lookup = "GET" if verb == "HEAD" else verb
    forms = _path_forms(path)
    # The forms resolve dot segments, which the pod's router does not: a ``{token}``
    # that is itself ``.`` or ``..`` is one segment to it, so the path is also matched
    # the way the router matches it.
    routed = _as_routed(path)
    return any(
        listed in (lookup, "*")
        and (any(loose.match(form) for form in forms) or strict.match(routed) is not None)
        for listed, loose, strict in patterns
    )


def is_credential_route(method: str, path: str) -> bool:
    """Whether ``method path`` may reach a route listed in ``_DENY_LISTED``: one that
    mints, returns or manages a credential, or defines a process that could mint one.

    For a caller that sends a request on another instance's owner session without
    holding that instance's router (``ctx.pods.api``), so the match errs toward yes
    (:func:`_path_forms`, :func:`_loose_pattern`). ``HEAD`` is read as the ``GET`` it
    mirrors. Only the listed set: the pane's chat-only write rule
    (``_DENY_OWNER_WRITE``) and its default deny are the relay's own.
    """
    return _may_reach(_LISTED_PATTERNS, method, path)


#: Every write an app driving its own test pod may send, with the only body fields it
#: may name: send a message (to a new slot key, it opens the chat, counted as no
#: person's session), retitle a chat, set the pod's approval mode
#: (YOLO, Trust, Reads, Normal: the owner's ruling). Each route's other fields and
#: every other write set the pod up or administer it, and a pod runs with its owner's
#: home, so none of them is here: closing a chat (it can remove a worker's checkout),
#: stop and interrupt (on a cron slot they cancel the job), Continue (it releases Pause
#: all), any approval or question answer (a standing grant, a browser site grant, a
#: background job's request), a message's set-up fields (a theme persona's consent, an
#: agent, a mode), and the create route itself, which counts every chat it opens as a
#: person's session and takes a project or work item.
POD_WRITE_FIELDS: dict[tuple[str, str], frozenset[str]] = {
    ("POST", "/api/chat"): frozenset({"message", "slot"}),
    ("PATCH", "/api/chat/slots/{slot}/title"): frozenset({"title"}),
    ("POST", "/api/chat/mode"): frozenset({"mode", "slot"}),
    # YOLO for the whole pod: ``/api/chat/mode`` refuses ``yolo`` while YOLO is off in
    # the pod's Settings, the default, and this is the one route that turns it on.
    ("POST", "/api/chat/yolo-scope"): frozenset({"scope"}),
}

#: The one YOLO scope ``POST /api/chat/yolo-scope`` may set: the whole pod. Off and per
#: chat are the owner's (per-chat YOLO does not reach an agent-origin turn).
POD_YOLO_SCOPES = frozenset({"gateway"})

#: The approval modes ``POST /api/chat/mode`` may set.
POD_APPROVAL_MODES = frozenset({"normal", "trust_reads", "trust", "yolo"})

#: One path segment as the pod's router reads it literally: no encoding, and not the dot
#: segments ``.`` or ``..``, while a key that only starts with a dot (``.smoke``) is one.
_SEGMENT = r"(?!\.\.?(?:/|\Z))[A-Za-z0-9_.:\-]+"


def _literal_pattern(canonical: str) -> re.Pattern[str]:
    literals = re.split(r"\{[^{}]*\}", canonical)
    return re.compile(r"\A" + _SEGMENT.join(re.escape(part) for part in literals) + r"\Z")


_POD_WRITE_PATTERNS = tuple(
    (method, canonical, _literal_pattern(canonical))
    for method, canonical in sorted(POD_WRITE_FIELDS)
)


def pod_write_route(method: str, path: str) -> tuple[str, str] | None:
    """The ``(METHOD, canonical)`` of :data:`POD_WRITE_FIELDS` that *path*, taken
    literally, is, or ``None``.

    The path is matched as it will be sent: exact method and case, no query, each
    ``{token}`` one plain segment, so a trailing slash, a dot segment, an encoded byte or
    a repeated slash matches nothing. What is checked is what is dispatched.
    """
    for listed, canonical, pattern in _POD_WRITE_PATTERNS:
        if listed == method and pattern.match(path):
            return listed, canonical
    return None


def app_refused_read(method: str, path: str) -> str:
    """The words of :data:`APP_REFUSED_READS` for the read ``method path`` may reach,
    matched as :func:`is_credential_route` matches, erring toward yes; ``""`` for none.

    Also ``""`` for a path the listed set or :data:`OWNER_ONLY_READS` refuses: that
    refusal says what it said before these reads were named.
    """
    if _may_reach(_LISTED_PATTERNS + _OWNER_ONLY_READ_PATTERNS, method, path):
        return ""
    for kind, patterns in _APP_REFUSED_READ_WORDS:
        if _may_reach(patterns, method, path):
            return kind
    return ""


def is_owner_only_read(method: str, path: str) -> bool:
    """Whether ``method path`` may reach a read in :data:`OWNER_ONLY_READS` or in
    :data:`APP_REFUSED_READS`, matched as :func:`is_credential_route` matches, erring
    toward yes."""
    return _may_reach(_OWNER_ONLY_READ_PATTERNS + _APP_REFUSED_READ_PATTERNS, method, path)
