# Shared Crew

Owner: `config.sections_shared_crew` (the `dashboard.shared_crew` section). The
sections below are filled in as each part of Shared Crew lands.

## 1. Purpose and boundaries

Shared Crew lets several people who can already reach one Crew work in it together.
It attributes what each person does, charges execution to the person who asked for
it, keeps one person from exhausting the host, and shows collaborators to each other.

It is an attribution and fairness layer, not an access layer. The network (Tailscale)
and the existing dashboard auth in `dashboard.token_auth`, including the direct
tailnet listener's `whois` (section 2, Who gets in), decide who may connect;
Shared Crew never admits a request auth refused, and never refuses one auth admitted
because an identity lookup failed. Every authorized collaborator has the same
application rights. There are no roles and no per-session ACLs. The one in-Crew
membership action is the owner's Tailscale invite (§2 Tailscale invites), which
shares this machine through Tailscale and admits the login that accepted, in
Tailscale mode only. Tailscale is the only access authority: Crew approves nobody
and nobody types the set of people who get in. The AWS SSM link is the one other path:
Session Manager proves nothing about the person to the gateway, so there the
owner's invite is the credential (§2 AWS SSM invites).

No permission scoping in this release: every collaborator a Crew admits has the same
rights, and no code path reads a role or an ACL.

A Crew is a machine identity, not a group of people. Its synthetic principal is the
Crew acting as itself; the people who may work in it are individual grants, and
several Crews may have overlapping member lists.

Status: proof of concept. `shared_crew.wiring` and `shared_crew.lifecycle` connect
the sections below at gateway start (`dashboard.server`). With every switch at its default the gateway
behaves as a single-operator Crew, and the direct tailnet listener binds nothing.

### Release gate

Shared Crew is behind one release gate until the owner ships it, the Feature
preview (`shared_crew.preview.preview_enabled`). Either of two things turns it
on: the gateway environment variable `KIROCREW_SHARED_CREW_PREVIEW=1` (true only
for exactly `1`), or the owner's stored choice in the keystone
`<data home>/shared_crew_preview.json` (`{"enabled": true}`, only a JSON `true`
counts; a missing, unreadable or malformed file reads as off). It is not a config
field and not a change-card or `FEATURE_PREVIEW_FLAGS` entry. The file is
written only by the owner-only `PUT /api/shared-crew/preview`
(`routes_preview`), and it is sealed like `decisions_consent.json`: on
`_CREW_SECRET_LEAVES`, `sandbox._CREW_READONLY_LEAVES`,
`_CREW_PRECREATE_READONLY_FILE_LEAVES` and `_CREW_CHILD_WITHHELD_LEAVES`, so an
agent can neither write it nor edit its way to opening the Crew.

The stored choice is read once when the gateway starts
(`preview.snapshot_at_start`, taken on the first `preview_enabled()` call) and
`preview_enabled()` answers from that snapshot, or from the variable, for the
life of the process. Routes, the direct listener and the lifecycle hooks are wired
at start, so a PUT applies on the next start.

`GET` / `PUT /api/shared-crew/preview` are registered whether or not the preview
is on (never 404 for the owner; a caller who is not the owner gets 403 through the
invite routes' owner gate). The answer is `{enabled, active, env_override,
restart_required}`: `enabled` the stored choice, `active` what this process runs,
`env_override` true while the variable forces it on, `restart_required` true when
the next start will answer differently. A PUT body is `{"enabled": bool}`; anything
else is 400 `invalid_body`. Each PUT is written to the SEL
(`shared_crew.preview.set`).

- Gate off (the default): `config.sections_shared_crew.load_shared_crew_config`, the
  runtime's one reader of the section, returns `SharedCrewConfig()` whatever
  config.json says. `admission_enabled`, `hard_limits` and every other
  `dashboard.shared_crew` switch read as their default, fair admission stays a
  pass-through and the gateway behaves as it did before Shared Crew. The stored
  values are not rewritten: only the runtime read is gated, so a save keeps them.
- Gate off also keeps question cards owner-only: `collaborators.is_collaborator_actor` admits no one and no collaborator socket receives a card, so `/api/ask-question` reads, answers and dismissals refuse non-owners as before.
- Gate on: config decides, as every section below describes.

Connected computers are off while Shared Crew is on, because ownership checks do
not yet prevent a teammate's chat from reaching another person's computer.

With the runtime fabric on, chat runtime sharing puts the owner's and every
admitted teammate's chats in one pool of agent processes, as one person's chats
share, unless `hard_limits` is on ([runtime-ownership](runtime-ownership.md), "Who shares").

`GET /api/shared-crew/capabilities` reports the gate as `shared_crew_preview` (true or false).
Each field's help in the Settings schema says it needs Shared Crew turned on in Feature Previews.

Advanced settings write through the existing config PATCH,
`PATCH /api/config/kirocrew` with `{"path": "dashboard.shared_crew.<key>", "value": ...}`
for `admission_enabled` and `tailnet_direct` (booleans) and `principal_concurrency`
(1 to 256), `crew_concurrency` (0 to 1024), `typing_idle_seconds` (3 to 60)
(integers; bounds from `SHARED_CREW_BOUNDS`). Advanced saves through the shared
per-path optimistic overlay and its restart pills come from the config schema.
`hard_limits` and `containment_enabled` are not in the editable set. The section reads as its
defaults while the gate is off, and `tailnet_direct` takes effect on the next start.

## 2. Identity

### Principal

`contracts.Principal` is the identity work and records are attributed to. Its `id`
is `principal_id_for(provider, issuer, subject)`: a deterministic, opaque digest, so
one person maps to one id on every device and tab without a registry, and the id does
not reveal the login. Email and display name are never inputs; two providers asserting
the same email are two principals. `DisplaySnapshot` is a label captured when the
principal was seen. A rename changes it and leaves `id` alone. It carries no avatar
URL, because a remote URL in a shared record is an outbound fetch someone else chose.

`PrincipalKind` separates a person (`human`), a device with no personal identity
(`machine`, such as an ACL-tagged tailnet node, keyed by node because every tagged
node reports the same login), Crew automation (`system`, one bounded principal per
named component from `Principal.system`), and `unknown`.

### Derivation

`identity.publish_actor` derives the principal once per request, after
`token_auth_middleware` admitted it and before the handler, and publishes an
`ActorContext` under `request[ACTOR_REQUEST_KEY]`. Handlers read it with
`identity.actor_of` (`viewer_principal` for the principal); a request with no
published actor reads as Unknown, never as the operator. The WebSocket upgrade
passes through the same middleware, so a socket's actor is the upgrade request's.
The browser never names itself: a principal is never read from a body, query,
header or display name, and `from_dict` exists only to read records this server
wrote.

Evidence, strongest first (`identity.derive_principal`):

| Request | Principal | Provenance |
|---|---|---|
| A request the Crew's relay client handed over and the relay ingress verified (`kiro_relay.caller.published_relay_caller`), checked first in `identity._derive_actor` and never followed by a `whois` | a teammate: `human` under provider `kiro`, issuer `kiro-relay`, keyed by the exact Kiro user ID (no case folding), labelled with the relay's name, else its email (only the part before the `@` when the whole domain is listed in `tunnel.relay_handle_email_domains`), else `Kiro user ...` and the ID's last 6 characters; the relayed owner of a personal Crew: the local operator's own principal id for the admitted owner subject, so the machine tab and the relay tab are one person | `kiro_relay` |
| An app identity (an app token, or an internal caller the middleware derived an app for) | `system`, component `app:<name>` | `internal` |
| The internal loopback secret (kiro-cli, MCP, doctor) | `system`, component `internal` | `internal` |
| Loopback peer forwarded by local `tailscale serve`, resolved and allowlisted by `tailnet.resolve_forwarded_peer` | `human` keyed by tailnet login; `machine` keyed by node for a tagged node | `tailscale_serve` |
| Tailnet peer on the direct tailnet listener, admitted by daemon `whois` of its own TCP `ip:port` (`tailnet_direct.DirectGate`) | `human` keyed by tailnet login (the stable user id is an alias); `machine` keyed by node for a tagged node | `tailscale_listener` |
| Tailnet peer reaching a widened bind on its tailnet address, no forwarding header, resolved by daemon `whois` of the socket address (`tailnet.resolve_direct_peer`) | `human` keyed by tailnet login; `machine` keyed by node | `tailscale_direct` |
| A request on the SSM listener's loopback port, admitted by a Crew invite (`dashboard.ssm_gate`) | `human` keyed by the invite id | `ssm_invite` |
| Loopback socket with no forwarding header at all, or the gateway's `AF_UNIX` socket from a peer the kernel confirms runs as this user (`kirocrew chat`; `identity._unix_peer_is_self`) | `human`, the local operator, keyed by the token subject; labelled `owner.owner_name` when the subject is one of the owner's (see Owner label) | `local_operator` |
| Anything else auth admitted | `Principal.unknown()` | `none` |

A relayed principal's email and name are display only. Its display `login` is always
empty: an author stamp read back from a transcript loses its provenance, so a login there
could reach an audit record. The email is only the label when the relay sent no name.
`tunnel.relay_handle_email_domains` (empty by default, read at gateway start into the
`RelayIngress`, and a saved change handed to it by the dashboard's `tunnel.relay_labels`
applier, so the next request is labelled by it) lists domains whose addresses are labelled by their handle: the domain
after the last `@` must equal a listed one ignoring case, so `a@sub.example.com` and
`a@example.com.example.io` keep the full address when only `example.com` is listed.
`audit.audit_principal` blanks the login of any `kiro_relay` principal as a backstop.
People records the relayed owner under the local operator's provenance
(`identity._people_principal`), so the owner's one entry never flips with whichever tab
spoke last, while the published actor keeps `kiro_relay` for every request-time gate. Its `kiro_relay` provenance is never `local_operator`, so every gate that
requires the local operator (the invite routes' owner gate, the operator-id fold in
`crew_mode.operator_ids`) still refuses or narrows a relayed owner, and the
provenance gates that ask whether the Crew is reached over a network
(`crew_mode.others_observed`, `memory_changes.crew_is_shared`) count it as one. A
relayed person is not a collaborator (`collaborators.is_collaborator_actor`).

A tailnet principal's subject is the lowercased daemon login under provider
`tailscale` and issuer `tailnet`; a tagged node's is `node:<name>`, because every
tagged node reports the login `tagged-devices`. The display snapshot is the login
(or node name) as the daemon reported it, so a rename never changes the id.

A person is keyed by their tailnet login on every transport, never by a display
name. `tailscale serve` names only the login, while the direct listener's `whois`
also names the stable user id (`UserProfile.ID`); the user id is an alias of the
login, never the key, so one person reaching the Crew through Serve and through the
listener is one principal with one admission budget. Every node of one user, a
re-created node and a node shared in from another tailnet (`Node.Sharer` set; the
principal is the node's owner, never the sharer) map to that principal. The
display name is a label only. The
device a person was seen from is the node key.

#### Direct tailnet listener

Release gate (requires `KIROCREW_SHARED_CREW_PREVIEW=1`): with the gate off,
`tailnet_direct_listener` reads `dashboard.shared_crew.tailnet_direct` as off
whatever config.json says, so the listener never starts, and no derived set is
installed, so `allowed_logins` decides the `tailscale serve` path as before. The invite, credential and avatar routes
under `/api/shared-crew/tailscale/` and the `/api/shared-crew/access` routes
answer 404 (`routes_invites.preview_only`), and the invite poller does not run.
The boot path imports none of the preview-only modules either
(`no-new-work-on-gateway-boot-path`): the route slice registers those routes
through `_preview_only` wrappers that import `routes_invites` / `routes_access`
on a preview request, `token_auth` imports `tailnet_direct` only once a direct
gate exists, and `start_dashboard` / `start_api_server` skip `lifecycle` and
`tailnet_direct_listener` entirely. `test_shared_crew_preview_gate_p2.py` pins
this in a fresh interpreter. With the gate on, everything below applies unchanged.

Invites follow the tailnet governance pin. Invites share this machine over
Tailscale, so they answer to the same `capabilities.tailnet_origin` ceiling as the
direct tailnet listener (`tailnet.is_governance_pinned_off`). While an enterprise
policy pins it off, the invite and credential routes (status, create, resend,
revoke, connect, disconnect) answer 404 (`routes_invites.governed`), and the accept
poller does not start. A pin that lands while the poller runs also stops it:
`tailscale_invites.sync` reads the pin again before it reads Tailscale, and once
more, audited, under the commit lock before it admits anyone. The People page
hides invite data it read before the pin. The capabilities read reports `invites: {state:
"unavailable", reason: "governance_pinned_off"}`, and the People page then reads
no invites and shows no Invite… control. Each route but the status read writes its
decision to SEL, as the poller start does; the status read and the capabilities
read are not audited. The avatar routes stay open, because People names and
pictures use them. There is no new scope or policy key for this.

With `dashboard.shared_crew.tailnet_direct` on (it is off by default; a value that
is not a boolean reads as off) and Tailscale running, the gateway also listens on this
machine's own tailnet addresses (`100.64.0.0/10` and `fd7a:115c:a1e0::/48`, from
the daemon's `status`) on the dashboard port (`dashboard/tailnet_direct_listener.py`).
It never binds a wildcard, a LAN address or any non-tailnet interface, and it does
not start beside a widened bind (`KIROCREW_BIND`), under a governance ceiling that
pins `capabilities.tailnet_origin` off, or when the daemon names no address or no
owner login. Loopback is unchanged. Off keeps the loopback-only listener; a change
applies at the next gateway start. The bind is fixed at start; a Tailscale that starts later, or
an address change, needs a gateway restart.

With `dashboard.shared_crew.tailnet_direct_https_port` set (`0` is off; 1024 to 65535)
the same addresses also listen at that port over TLS
(`dashboard/tailnet_direct_tls.py`, imported only once a port is set). The certificate is the one `tailscale cert`
issues for the MagicDNS name (`tailnet_serve.issue_cert`, governed like a publish); the
files sit in the data home's top-level `tailnet-tls/` leaf, which the sandbox masks
(`sandbox_leaves._CREW_HIDDEN_LEAVES`, with the tool gate's `security.paths_lists`). The
issue and the `load_cert_chain` both run in the executor, into a new
`_ssl_compat.server_context()` that no site holds yet (`tailnet_direct_tls.load`); a context
a running site holds is never loaded again. The sites start in a background task
(`tailnet_direct_listener._serve_https`) after the plain ones are published, so a slow first
certificate never holds the boot or the plain link. That task asks again every day, and each
round reads `tailnet_serve.serve_state(...).port_free` first: `False` while the sites serve
(Serve now answers that port) withdraws them, their link and the origin the task added; `None`
(the status could not be read) keeps the running sites and asks again next round; sites that
do not serve are bound only when it is `True`. With the port free, a round with no
certificate keeps the sites in service, the same certificate changes nothing, and a new one
replaces the sites (released, then bound on the new context). The bind is
all-or-nothing (`tailnet_direct.start_sites(..., require_all=True)`): an address that will not
bind, a cancellation or an error mid-bind releases what was bound, and the HTTPS link is
published only once every tailnet address serves; otherwise it is withdrawn and the next
round tries again. The task owns its sites and releases them when it ends; `on_cleanup`
cancels and awaits it (`stop_https_renewal`). A withdrawal, by a failed rebind or the task
ending, also takes the `https://` origin back out of `allowed_origins`, unless it was in the
set before the task added it. Once HTTPS has served in this process, a withdrawal publishes
the numeric IP links without the plain `http://<magicdns-name>` one, which a browser that saw
the HSTS header would upgrade to a handshake the plain listener cannot answer. The HTTPS sites
are not recovered by `ListenerGuard`: a site Windows closes after a failed accept stays down
until the gateway restarts, while the gateway's loopback listener keeps its own guard. The published capability
carries the bound listeners' origins (`DirectTailnet.origins`) apart from the shown links, and
`origin.withdraw_refused_origins` exempts those, so the plain MagicDNS listener keeps its
origin while its link is not shown. `dashboard.tailscale.https_port` is reserved only while
`dashboard.tailscale.enabled` is on; the live `serve_state` check applies either way. A
change card ranks the port as widening when it turns on or moves and tightening at `0`
(`change_card_catalog_plans._listener_port_risk`): a tailnet ACL may let a person reach
this port and not the plain one. The sites share the plain listener's gate, so admission is unchanged
and reads no forwarded header; the `https://<magicdns-name>:<port>` origin joins the
allowlists and leads the published links, which then omit the plain `http://<magicdns-name>` one (the
dashboard's HSTS header makes a browser rewrite it to `https`). Nothing about it depends on the platform: it
needs no proof about a proxy, so it works on Linux and Windows where the
`tailscale serve` owner sign-in does not. The port is skipped, with a warning, when it is
the dashboard's own or the Tailscale Serve integration's while that is on, when `tailscale serve status` shows it in use or cannot be read
(`tailnet_serve.serve_state(...).port_free` is not `True`), below 1024 or above 65535 (the loader reads it as
off), the machine has no MagicDNS name or HTTPS is not enabled for the tailnet; the plain
listener runs either way. On Linux `tailscale cert` needs root or
`tailscale set --operator=$USER`. The context is built from the
interpreter's own `ssl.SSLContext` (`_ssl_compat.server_context`) because the gateway
injects truststore's client-side class on macOS and Windows.

A request is on the direct listener when the local end of its TCP connection is one
of those addresses (`DirectGate.owns`). `token_auth_middleware` decides it before
any token is read:

| Check | Refusal (403, `code: tailnet_direct_refused`) |
|---|---|
| Socket peer is a tailnet address | `not_tailnet_peer` |
| Socket peer is not one of this machine's own tailnet addresses (a local process uses loopback) | `self_connection` |
| No `Forwarded`, `X-Forwarded-*` or `X-Real-IP` header | `forwarded_header` |
| Daemon `whois` of the peer `ip:port` names a node key and a user with a stable id | `whois_failed` |
| Same node key as the connection's earlier answer | `node_changed` |
| Tagged node: one of its tags is a `tag:<name>` entry the seed carried over | `tagged_node_not_allowed` |
| Person: any person the `whois` names, untagged with a stable user id | none; Tailscale already decided |

Only the `whois` answer is cached; the admission rule runs on every request, so a
person Tailscale stops naming is refused on the next request, with no restart. An admitted request needs no dashboard token.
The owner (stable user id and login both match this machine's node,
`tailnet_direct.is_owner`) carries the owner's dashboard subject (`owner_id`, else
the bootstrap `local-app`) and `auth_owner_whois`, so every owner-gated route
answers it (`dashboard.tailnet_owner`). Two irreversible actions, `DELETE
/api/shared-crew/tailscale/credential` and `DELETE /api/sessions`, also need
`X-Kirocrew-Confirm: irreversible`, which the dashboard sends only after its own
confirm dialog; without it the answer is 428 `confirm_required`. Anyone else is the
dashboard user `tailnet:uid:<id>` (a tagged node `tailnet:node:<name>`), which never
matches the owner subject; that person is a teammate and passes the owner gate on
every route but the Terminal's (§2 What a teammate may do). A token or cookie it carries is ignored, except an app token,
which runs the ordinary token flow so the app keeps its scope. Strict internal
paths and the internal secret are refused on this listener. It cannot mint a
bearer link (`_caller_bounds` lends no lifetime), and `/api/auth/me` reports
`auth_method: tailnet_direct`. A `Tailscale-User-*` header is never read here.
Browsers get the refusal as a page, everything else as JSON.

The owner's own request through `tailscale serve` takes the same owner shape without
a token (`tailnet_serve_owner.admit`: kernel-proved daemon client whose holding process the proof names (macOS), `whois` login on the
allowlist and equal to the owner's login, trust opted in and readable, a connection serve reached over its HTTP handler, not the machine's own address, no sign-in link, valid session cookie or app credential, no internal secret), so
the MagicDNS name signs the owner in as the direct address does. A teammate or a
tagged node behind serve still presents a token. Detail:
[dashboard-token-auth § tailscale serve](dashboard-token-auth.md#tailscale-serve-the-owner-needs-no-token).

`whois` is not run per HTTP request. It runs once per connection and is cached per
`ip:port` for `WHOIS_TTL_SECS` (30 s; a failure for 2 s; at most
`WHOIS_CACHE_MAX_ENTRIES` entries). A WebSocket upgrade always asks again, and an
open WebSocket is re-verified every `WEBSOCKET_REVERIFY_SECS` and closed when its
peer stops verifying. Any `whois` failure rejects the request; there is no
Unattributed fallback on this listener.

The daemon is reached with `tailnet_localapi`, LocalAPI first, then the CLI. Every
location is one the gateway user cannot write: a socket or token file must be
root-owned in a root-owned directory, and a CLI found on `PATH` is used only when
it resolves to a vetted install location (`tailnet._CLI_CANDIDATE_PATHS`). Nothing
is installed. The method used is reported in the capabilities
(`tailnet_direct.method`). The CLI fallback spawns through `tailnet.run_cli_json`,
and answers are parsed by `tailnet.whois_identity`, `tailnet.dns_name_from_status`
and `tailnet._self_login`, the same code the `tailscale serve` path uses, so both
paths give a peer the same login and node name (`Node.Name` first).

| Platform | Order | Status |
|---|---|---|
| Linux | LocalAPI unix socket (`/var/run/tailscale/tailscaled.sock`, `/run/tailscale/tailscaled.sock`), then the CLI | code path and tests; live check on a host with Tailscale pending |
| macOS | open-source daemon socket (`/var/run/tailscaled.socket`), standalone app LocalAPI (`/Library/Tailscale/ipnport` and `sameuserproof-<port>`), CLI on `PATH`, CLI in `/Applications/Tailscale.app/Contents/MacOS/Tailscale` | code path and tests with fakes; unverified on macOS |
| Windows | CLI in `C:\Program Files\Tailscale` | code path and tests with fakes; unverified on Windows |

`whois` names the user who owns the Tailscale node, not the operating-system user
at that machine. Several people sharing one node are one principal; each of them
needs the token path to be told apart. People says so.

Supported topologies:

| Topology | Names people | Admission |
|---|---|---|
| Direct tailnet listener (off by default), Linux | yes, by stable user id | `whois`, no token |
| Direct tailnet listener, macOS and Windows | yes (code path, unverified on those systems) | same |
| `tailscale serve` to loopback, Linux with `tailscaled` as root | yes, by login | token plus derived set |
| `tailscale serve` to loopback, macOS with the standalone Tailscale app's root network extension | yes, by login | token plus derived set; no token for the owner's own login on another device while `tailnet_direct` is on ([dashboard-token-auth § tailscale serve](dashboard-token-auth.md#tailscale-serve-the-owner-needs-no-token)) |
| `tailscale serve` to loopback, Windows, Linux with a non-root `tailscaled`, a macOS daemon running as the gateway's user, the macOS App Store build | no, Unattributed | token plus derived set |
| Widened bind reached on a tailnet address | yes, by login, attribution only | token |

The serve and widened-bind rows require the existing identity-trust opt-in
(`dashboard.tailscale.trust_identity` with a non-empty `allowed_logins`, i.e.
`TailnetTrust.enforces_identity`). Without it no daemon lookup runs on those paths
and tailnet callers are Unknown. The serve row reuses the middleware's existing
resolution, allowlist deny and pin unchanged. The widened-bind row is attribution
only: its lookup runs after the auth decision, shares the whois cache and executor,
and is read by neither the pin (a direct peer stays `ip:`-pinned) nor the
allowlist, so it cannot admit or refuse a request.

Loopback alone is not proof of a trusted proxy: a loopback request carrying any
forwarding header (`origin.is_proxied_request`) is never the local operator, and
its forwarded address is attributed only through the daemon. Under the preview it is read
only after the kernel proves the client end of the loopback socket belongs to `tailscaled`
(`tailnet_proxy_proof.loopback_client_is_daemon`, Linux and macOS; elsewhere the serve row
never resolves and such a caller is Unknown). Without the preview the proof does not run,
so the daemon still names the peer and an off-list login is denied on every platform,
as before. Only a Tailscale daemon running as root is
that proof (any user can name a process `tailscaled`), so a local token holder adding `X-Forwarded-For` is Unknown,
not the person it names. On Linux the socket owner comes from `/proc/net/tcp{,6}` and the
daemon is a process named `tailscaled`. On macOS (`tailnet_proxy_proof_darwin`) `netstat -anv`
names the pid that last used the client socket, the executable name from `proc_pidpath` must be `tailscaled` or the Tailscale network extension
(`io.tailscale.ipn.macsys.network-extension`, the standalone build's root extension and the only one verified on a real Mac; the App Store build's extension is not accepted) for that
pid (the app, the CLI and a different root process holding the socket are not the daemon), and
`platform_compat.darwin_uid_for_pid` (`proc_pidinfo`) gives its effective uid, which must be root's or a running
Tailscale daemon's and not the gateway's. All of it runs as an unprivileged user. The holder
is read from the fixed columns around the `process:pid` field because the process picks its
own name, and a netstat table without that column (`proof_support` reports
`platform_unprovable`) proves nothing. A name cut at a line break leaves its kernel columns on the first line, which keeps
its endpoints but has no holder, and its continuation line clears the holder of the row
it continues; a continuation before any row makes the table unreadable. The lookup requires exactly one matching `ESTABLISHED` row with an intact
holder; a duplicate still counts even if its holder is unreadable. Under the preview, without the proof the allowlist still
decides admission (`tailnet.forwarded_peer_refusal`): a forwarded tailnet request is admitted, as
Unknown, only when the daemon's `whois` of its single forwarded address names an
allowlisted login, and refused otherwise, so access never widens where names cannot
be proven. Without the preview the serve path is as before: an unresolved peer falls
through to token auth (fail-open on availability, `rfc-tailnet-dashboard-access`).

Supported matrix for the serve row: Linux with `tailscaled` running as root and macOS
with a root Tailscale daemon (the standalone app's network extension) name people; Linux with a
non-root `tailscaled`, a macOS daemon running as the gateway's own user, the macOS App Store build, and
Windows admit allowlisted people as Unknown. Windows has no owner lookup for a
loopback socket in this build, and `tailscale serve` does not register its loopback
connections for a `whois` by port. The direct tailnet listener names people on every platform. When it is active,
`attribution` is `available` and the capabilities carry `attribution_via:
tailscale_direct` and `tailnet_direct` (`state`, `reason`, `method`, `urls`,
`owner_login`, `addresses`). Otherwise, when identity trust is on and
the gateway listens on loopback only, `host_power.probe_after_start` runs
`tailnet_proxy_proof.proof_support()` in a background task after the listener
accepts requests and records it (`access.note_proof_gap`); `attribution` reports
`degraded` (`not_checked`) until then, and afterwards
`unavailable` (`platform_unprovable`, `daemon_same_user`) or `degraded`
(`daemon_not_found`). A
`Tailscale-User-Login` header that disagrees with the daemon drops the
attribution. A non-loopback peer that sends `X-Forwarded-For` is a proxy on
another node and is Unknown. Funnel, other reverse proxies and unverifiable
forwarding headers resolve to Unknown.

Failure never changes access. Derivation runs only on an admitted request, and
an exception anywhere in it publishes Unknown. A request auth refused publishes
nothing.

`ActorContext.auth` is a copy of what the middleware decided, kept for audit. It is
not a second decision. `correlation_id` is the client's `X-Correlation-Id` when it
is a short plain token, else the server's `request_id`.

### Owner label

The owner is the person at this machine. `owner` holds who: the bootstrap
subjects `local-app` and `local-startup`, the configured owner id
(`owner.set_owner_subject`, set by `wiring.install` from `state.owner_id`; default
`local-app`) and the owner's tailnet login (`access_set.owner_login`) are one
person (`owner.owner_principal_ids`). Principal ids never change: they come from
the token subject or the login alone.

The one name shown for the owner is `owner.owner_name`, read from caches only
(never a spawn or a daemon read on the request), first non-empty wins:

1. A name the Kiro relay or control plane gives the owner. None exists in this
   build: a relay stream names only its caller (`userName`/`userEmail`) and the
   lease names the Crew, not its owner, so the step has no source.
2. The e-mail of the Kiro account this machine is signed in to
   (`owner.login_email`). The gateway reads it once after the bind
   (`owner.warm_login_email`, started by `lifecycle.install_lifecycle`'s
   maintenance starter) from `sessions.fetch_local_identity`: `kiro-cli whoami` on
   the kiro-cli route; the vault stores no e-mail, so on Crew's own sign-in the
   first usage reading brings it. Every usage reading the dashboard publishes
   (`sessions._publish_usage`) records the e-mail it names, or none, so a sign-in
   change moves the label with the next reading. A value that is not an e-mail
   (`relay_client.protocol.is_display_email`) records none.
3. The owner's Tailscale `DisplayName` (`SelfNode.display_name`, from the status
   `User` entry of `Self.UserID`, published with the owner), else their Tailscale
   login (`access_set.owner_login`).
4. This machine's name, `owner.machine_name`.

It labels the owner's local principals (`identity.local_operator_principal`, the
owner's subjects only) and the mode route's `owner_label`, so the Sessions creator
filter and the host sandbox line show the same name. A host name such as an EC2
private DNS name names no one, so while the label is only step 4 the mode route
says so (`owner_label_is_machine`) with the owner's principal ids (`owner_ids`,
`owner.owner_principal_ids`, sent only then), and the browser reads the owner as
"Crew owner" everywhere it names a principal (`sharedCrewUi.principalName`, from the
cached mode): message bylines, session creators and their initials, the Started by
filter and People. The match is by principal id with no login, never by name, since
a teammate chooses their own display name; old rows stamped with the host name carry
the owner's id and match too. The host sandbox card then says "the Crew's owner"; People keeps
the machine name as the owner row's detail line. `owner.machine_name` is macOS `ComputerName` read once through the fixed path
`/usr/sbin/scutil` (never `PATH`), else the Tailscale daemon's `Self.HostName`
(`SelfNode.host_name`, published when the owner is learned), else the OS host
name, else the token subject. It never raises. The `scutil` lookup never runs on an
event-loop thread: `wiring.install` warms the cache on a daemon thread
(`owner.warm_machine_name`), and a label read on the loop before it lands answers from
the fallbacks. An owner who reaches the Crew
through the direct listener keeps the tailnet identity `whois` named. Another
local subject keeps its subject as its label.

### Observed collaborators

`people` keeps a bounded in-memory record (`MAX_OBSERVED` principals, LRU) of the
human and machine principals seen on authorized requests, with first and last
sighting and a device count (a digest per node, at most `MAX_DEVICES`). Unknown
and system principals are not recorded. `people.people_view` builds the People
body: it merges that record with the creators recorded on persisted sessions,
with the people the local Tailscale daemon lists and with the people a persisted
session names as having written in it besides its creator (the catalog row's
`other_participants`, see *Participants*), in that order, so a person keeps the first row
they have. The route builds that body in a worker thread
(see *Session list query*). Each row names its `sources`
(`observed`, `session_creator`, `tailscale_share`, `session_participant`), so an
observation is never presented as membership, and carries `is_owner` (the row's
principal is one of `owner.owner_principal_ids`). An owner viewing always has a row, and the owner's
local-token rows fold into one, matched by principal id because a creator read
back from public attribution carries no provenance. Only the owner's People lists
`tailscale_share` rows: the daemon names every user this machine can see, ordinary
tailnet members included, so the route reads it for the owner alone and a
collaborator's People never carries the login of someone who did not come in.
`tailscale_share` rows
(`tailscale_sharees`) are users who own a node in the daemon's `status` with peers
(`tailnet_localapi.status_with_peers`, parsed by
`tailnet_direct.parse_tailnet_users`) and who are not this machine's owner; a
tagged node has no person and is skipped. The parser retains at most
`MAX_TAILNET_USERS` people in first-seen peer order and logs one warning per
status snapshot with the count of otherwise eligible people omitted by that cap.
One row per retained user is keyed by tailnet login through
`identity.tailnet_principal`, so the id is the one the same person gets
when they connect and the row then merges into the observed one. An unobserved
row has null `first_seen_at` and `last_seen_at`, `devices` 0 and
`sessions_created` 0, and carries `tailscale_user_id` and, when the daemon gave a
plain https one, `member.profile_pic_url`. They need no Tailscale API key and no
`allowed_logins`. The daemon read runs off the event loop under a 6 s budget and is
cached 15 s (`CACHE_TTL_SECS`); a failure yields no such rows and never fails the
route. A `session_participant` row lists a non-owner writer no other source names,
so after a restart People still lists a teammate who only wrote in sessions someone
else created; it is display only, with null `first_seen_at` and `last_seen_at`,
`devices` 0 and `sessions_created` 0. `directory.state` is `unavailable` because this build has no
authoritative assigned-user directory. Per-person `usage` is `null`, and
`usage_available` false, until the admission layer registers a reader
(`people.register_usage_source`). `usage_off` is true when no reader is registered
or the reader raises `people.UsageOff` (fair admission off), and false when a reader
failed, so the panel tells an unavailable count from one the Crew does not keep. A row reports the usage charged to its principal
id; an owner local-token row reports the sum over every id in
`owner.local_owner_principal_ids`, counted once after the fold.

### People and setup modes

`crew_mode` puts every Crew in exactly one mode, served by `GET
/api/shared-crew/mode` (dashboard user only, 403 otherwise). The session list and
the error state follow it, and the modes never mix:

| Mode | When | People shows | Session list |
|---|---|---|---|
| `personal` | no setup path is available or degraded, the Crew is not a team Crew on the Kiro relay, and no principal but the local operator viewing has been seen (the operator's bootstrap subjects `local-app`, `local-startup` and the configured owner are the same person; session creators are matched by id, never by a stored provenance) | the connection sources (Tailscale and AWS SSM as dashed "not set up" cards for the owner) and the People list | no creator bylines, no All/Mine control |
| `network` | a Tailscale or SSM path is on, the Crew is a team Crew on the Kiro relay (`relay_team`), or a network person or another operator has been seen | the connection sources and the People list | bylines, filter |
| `invalid` | the tailnet login allowlist could not be read | one error state with the reason code, in place of the sources and the list | bylines, filter |

The connection sources are not exclusive: the mode body's `sources`
(`crew_mode.sources_view`) lists every source at once, in this order, each as
`{id, state, reason, people}`:

| `id` | `state` |
|---|---|
| `tailscale` | the Tailscale setup path's state |
| `ssm` | the AWS SSM setup path's state |
| `organization` | `available` only while an organization Console manages access; `unavailable` with `not_offered` in this build |
| `kiro_login` | `available` while the relay client holds a host connection as a team Crew (`routes_identity._relay_team_crew`, from the relay ingress's `HostBinding`), else `unavailable` with `not_configured` |

`people` counts the distinct principals this process saw come in through the
source, read from the provenance the server derived (`crew_mode.viewer_via`). A
person the Tailscale daemon lists who never connected has not come in, and a
session creator or participant carries no provenance, so none of them is counted;
the count resets on restart with the observed list. A gateway that sends no `sources` gets them in the
browser from its setup paths and mode (`sharedCrewMode.connectionSources`), each
counted from the People rows of that source.

The session list's bylines and filter, message bylines and presence chips are all
part of the Shared Crew preview, except on a team Crew on the Kiro relay, whose
teammates get in without the preview and so are named without it too. They show
only when the preview is on (`shared_crew_preview`) or the mode body reports the
`kiro_login` source on (`sharedCrewMode.relayTeamCrew`), the mode is read and not
`personal`, and someone besides the owner has joined: a non-owner People row this Crew saw on an
authorized request since it started (`sources` holds `observed`;
`sharedCrewUi.someoneJoined`). A row known only as a session's creator (a Slack
sender) or participant, an unused invite or a directory entry has not joined. The
observed list is in memory, so after a restart these surfaces return once a teammate connects
again. One rule decides it for every surface
(`sharedCrewMode.showsTeamAttribution`, read through `useTeamAttribution` and
`useSharedCrewListView`); with the preview off the browser reads the mode, to
learn whether this is a relay team Crew, and reads People only on one. Nothing
else of the preview follows: the People tab, invites, the SSM and Tailscale paths
and the other `dashboard.shared_crew` switches still wait on it. Until then the
dashboard looks as it does for one person.

With the preview off, a failed mode read is reported (the sidebar's mode notice,
the chat strip's `session-collab-error`) only on a Crew known to be a relay team
Crew: the mode answer this page still holds says so (`sharedCrewMode.relayTeamCrew`
on the cached mode). On any other Crew there are no names for the failure to
cost, so it shows nothing. Limit: a first read that fails before this page has
had a good answer shows no notice; the names appear when a later read succeeds.

The same rule shows the sidebar's identity row (`SidebarIdentityRow`, under the
header): "<name> via Tailscale" or "via Systems Manager" (the name alone at
this machine, over Kiro Login, the default way in, or on an unnamed path, from
the mode body's `viewer_via`), naming who this tab's sends are recorded as before
they are sent, and a read-only "Shared". Who is here now is left to Settings >
People. It has no toggle. Because it follows
the same rule, a relay teammate sees the identity row whether the preview is on or
off, as they see the bylines.

A team configuration is refused (`crew_mode.team_config_problem`) with reason
`network_identity_config_unreadable` while the tailnet login allowlist could not be
read in full (`config.resolution.tailnet_identity_unknown`, recorded by `access.note_tailnet`
at start and by `access.renote_tailnet` on each live tailnet change, so a list that loaded
only in part counts as unreadable).
The gateway logs the refusal at start (`crew_mode.validate_at_startup`, from
`wiring.install`) and `lifecycle.team_config_middleware` refuses every tailnet
person with 403 `{error, code: team_config_invalid, reason}` while it holds. The
local operator keeps working and sees the error in People. An invalid team setup
never falls back to personal mode, and the browser treats an unreadable mode route
as an error, not as personal.

The mode body: `mode`, `crew_id` (the gateway id; it keys the browser's remembered
list filter), `viewer`, `viewer_ids` (every principal id the viewer writes as, `owner.viewer_ids`:
the owner's are `owner.owner_principal_ids`, anyone else's is their own, an Unknown
viewer's only Unknown), `team_config` (`state` `not_configured` | `invalid`, with
`reason`, `capability`, `cause`), `console` (always `not_offered`), `adapters` (the
setup paths), `sources` (above) and `workload_identity_ref` (always `unavailable`). It also carries
`viewer_via` (the viewer's path, `crew_mode.viewer_via`: `kiro_login`,
`tailscale`, `ssm`, `local` or `unknown`), `owner_label` (`owner.owner_name`) and
`owner_label_is_machine` (`owner.owner_named_by_machine`: true when that label is
only step 4, this machine's name) with `owner_ids` (the owner's principal ids, empty
otherwise) and `edit_rule` (`{preview, is_owner, relay_teammate}`, `edit_rule.edit_rule_view`: the
viewer's side of the edit rule below, read whatever the preview is). Display only: none of them
grants or refuses anything.
The Tailscale link
is a fixed public documentation page.
Identity is never inferred from the OS user or a typed label, and loopback alone
yields the local operator only together with a dashboard token.

People has no role control in any mode. The page is the connection sources, then
one People list, then the owner's Advanced section (`PeoplePanel.tsx`).

**Connection sources** (`PeopleSources.tsx`): one card per source in `sources`, the
ones that are on first. Each shows its status badge ("Connected", "On, but not
reachable") and "People: N" from its `people`.

- Tailscale: "Reachable at <host>" from the direct link, the owner's "Invite…"
  and "Manage people in Tailscale", and the Crew link with its Copy (the owner
  copies the whole invite message, a teammate the link).
- AWS SSM: the listening port from the owner's SSM status, and the owner's "Make
  invite link".
- Your organization: shown only while `available`; "Managed by admin", read-only,
  with the server-validated Console link ("Open console"; `consoleUrl`, any mode).
- Kiro Login: shown only while `available`; read-only, with no invite button,
  since that sharing is managed outside Kiro Crew.

Tailscale or AWS SSM not set up is a dashed card for the owner with its setup
button, which opens the source's guide (`SharedAccessSetup.tsx`); a Tailscale card
not set up keeps the owner's "Invite…" when the invite read answered. A teammate
(`useViewerIsNotOwner`) sees only the sources that are on, and each invite button
there disabled with a lock and "Only the owner of this Crew can invite people."

Each invite button is the one invite entry (`InviteEntry` with the card's
`transport`), and every one opens the one invite dialog (§7) on its own pane.
Inviting adds a person to the source, which is the sharing step. People has no
access card, no approval list and no Approve or Dismiss control.

**People list** (`PeopleCrew.tsx`): one list, "People · N". Each row carries the
chip of the source it came in through (`sharedCrewUi.personSource`: Tailscale for a
`tailscale_*` provenance or a `tailscale_share` row, AWS SSM for `ssm_invite`, Kiro
Login for `kiro_relay`, Your organization for a `directory` row or, while the mode
is `console`, any row not at this machine); the local operator carries none, and
a session creator with no provenance takes the one source that is on, else none
(`sharedCrewUi.soleSource`; Remove still reads only the derived provenance). The
same person can be a row once per source, and a line under the heading says so;
N counts those rows, so the number matches the rows a reader sees. Once the rows
are read, each source card counts the distinct people under its chip, by login,
else by an e-mail label, else by id, never by a bare display name
(`sharedCrewUi.distinctPeopleCount`); the owner's local rows read
`owner.owner_name` for every reader (`people_view`), so the owner and their own
relay row count once there. "You", "You · Host" (the viewer who is this
machine's owner) and "Crew owner" mark rows as before.

Remove sits only where it works, for the owner: an SSM person (Remove revokes the
invite they opened); a person or invite of a single-use Tailscale invite (Remove);
any other Tailscale person links to Tailscale's users page ("Manage in Tailscale"),
since revoking a reusable link would remove everyone who used it. A person your
organization manages reads "Managed by admin", read-only, for every viewer. A Kiro
Login person has no control.

Invites whose person is not a row yet are rows of the same list, with their
source chip, after the people, and are not counted in N
(`sharedCrewUi.waitingInvites`, which takes invites from any sharing path by
their `transport`): every pending email invite the server returns, and an accepted email invite
whose accepting login is no current member's, so a share that outlives its person's removal stays removable. An SSM
invite nobody has opened has "Revoke invite". A row that is
only seen or named by the daemon is not a member: its invite is live at Tailscale and stays
listed, revocable. The client never decides that a pending invite is superseded: `sync` deletes
it, and one whose delete failed is still live, so it is listed and removable. A
Crew that cannot say who people are lists only the invites under the sources.

Settings reports a failed capabilities read with an error notice and retry even
when the unknown preview gate hides People. With cached preview capabilities,
People owns that notice while open, keeping its drafts mounted. The connection
sources section owns invite-status failures, once for the page (including a
successful response with a sync error); an open invite dialog owns the same notice
instead, with retry and its draft retained. Failed invite reads never become an empty People list.
Missing optional routes and initial owner-only refusals still hide invite controls.

### Who gets in

Tailscale is the only access authority: the tailnet ACL and device sharing decide
who can reach this machine, and Crew approves nobody itself. The direct listener
admits every `whois`-verified untagged person, and Tailscale still names them, so
identity, attribution and owner rights come from `whois` as above. A tagged node is
refused unless a `tag:` entry was carried over in the seed below. The
`not_tailnet_peer`, `forwarded_header`, `whois_failed`, `node_changed` and
`self_connection` refusals are unchanged. Removing a person is done in Tailscale
(remove them from the tailnet), or in People: a person who came in by a single-use invite has
Remove on their row (the revoke route), which ends that share; anyone else (a reusable link admitted them, or the
owner never invited them) has a "Remove" link to the Tailscale users page.

The `tailscale serve` path and mobile setup check a login against a derived set
(`shared_crew.access_set`), never typed:

| Member | Matched by | Source |
|---|---|---|
| the owner | stable user id and login of this machine's node | daemon `status` at start |
| a person who accepted a Crew invite | the accepting login (`acceptedBy.loginName`) | `tailscale_invites` members |
| the migration seed | login, or `tag:<name>` for an ACL-tagged node | `dashboard.tailscale.allowed_logins`, read at the first start, only shrinks |

Before the dashboard binds, the gateway publishes an owner-only placeholder
(`access_set.install_placeholder`, no I/O); `tailnet_direct_listener.start` reads
the set after the bind. All three start paths install the set this way. The
ordinary dashboard does it through `prepare_at_start` and `start_after_bind`. A
`gateway --headless` start calls `prepare_tailnet_path` before the bind, which
records the tailnet path with `loopback_only` true because that bind is always
loopback, and `finish_access_set` after it, and starts no direct tailnet listener.
The reduced `--slack-only` server calls `prepare_access_set` and
`finish_access_set`. At the first gateway start with a readable tailnet section,
`access_set.install` copies `allowed_logins` (logins and `tag:` entries) into the set
as its seed and marks it seeded. After that the seed only shrinks: at each start an
entry no longer in `allowed_logins` leaves the seed, and an entry added later admits
nobody. A list the running gateway takes live narrows the seed the same way before
open connections are judged again (`access_set.narrow_seed`, from
`tailnet_live.apply_change`), so a removed login is refused at once. Only a list that
read whole, with the identity policy known, is written to the stored seed, at a start or
live: the loaded section says whether its list read whole whatever `trust_identity` says
(`sections_tailnet.allowlist_read_whole`; a value that is not a list reads as empty), and
`resolution.tailnet_identity_unknown` says whether the policy is known. Any other list,
at a start (`access_set.install(..., readable=False)`) or live, denies every seed entry
it does not name and writes nothing; the next change replaces that limit, so the repair
admits again. The watch marks the list while it did not read whole, so a repair that
reads as the same entries still reaches the applier. People lists the carried-over entries. With the set installed,
`tailnet.login_allowed` reads the set and ignores the list it is handed. The invite
flow still mirrors an accepted login into `allowed_logins`, because `trust_identity`
needs a non-empty list for the serve path to resolve identities at all. The mirror is
written only after the member row is durable, so revoke always finds whoever a seed
could hold; a failed mirror write keeps `mirror_pending` on the row and the next sync
retries it. The
dashboard has no control that edits the list.

Owner routes (`shared_crew.routes_access`, the invite routes' owner gate):

| Route | Does |
|---|---|
| `GET /api/shared-crew/access` | carried-over entries, `first_share` |
| `POST /api/shared-crew/access/first-share/ack` | record the first-share acknowledgment |

Revoking an invite deletes it at Tailscale, which ends the share, takes every
login the person came in under (current, recorded at each accept, and named by the
daemon since start) out of the set, the seed and the config mirror, refuses them
live on the serve path, and closes their open dashboard sockets and any forwarded
socket nobody could name (`routes_invites.close_revoked_sockets`). Crew stops no
work itself. Revoking and `tailscale_invites.sync` commit one at a time
(`_commit_lock`): `sync` reads the invite state again under the lock, and an invite
Crew made that was revoked after the list was read admits nobody. Create, revoke and
`sync` read the connection (`_api`) under that lock too, so the read never overlaps
another commit's write of the state file; `sync` drops the lock for its list call
and takes it again to commit. Every revoked id
is also kept in the store (`revoked_invite_ids`, the newest 512), so a sync that
holds a reusable link as accepted by someone new admits nobody by it, even while a
removed member's row still names that link. A refused read on these owner-only
routes, and on the team-config gate, is written to SEL
(`routes_invites.audit_read_refusal`); a refused write stays one record, from the
request audit.

**First share.** While nobody but the owner is in the set and the owner has not
acknowledged it, the first invite (with a key connected) answers 409
`first_share_ack_required`. People shows a confirm first: they will see all N
sessions and Crew memory (M items), counted from the session catalog and the global
memory store; on a laptop host it adds that teammates lose access while the host
sleeps. The acknowledgment is stored once per Crew.

**Keep awake.** `host_power.detect_laptop` reports a battery from
`/sys/class/power_supply` (a `Battery` that is not a peripheral's `Device` scope),
`/usr/bin/pmset -g batt` on macOS, or `GetSystemPowerStatus` on Windows; anything
else is unknown, never a laptop. The gateway's prevent-sleep poll has a third
reason, `host_power.shared_use_wants_awake`: a collaborator (a Tailscale person who
is not the owner) has a dashboard socket open, or work charged to an invited person
or anyone `whois` named on the direct listener is queued or running. The existing
`power.SleepInhibitor` holds the host awake (`caffeinate -i -w <gateway pid>`,
`systemd-inhibit --what=idle:sleep`, `SetThreadExecutionState`), each helper
resolved from a fixed system path, and releases it when that stops. On Linux the
paths of `systemd-inhibit` and `sleep` are built from the shared trusted folders
(`platform_compat._TRUSTED_SYSTEM_BIN_DIRS`), which include NixOS's
`/run/current-system/sw/bin`; `PATH` is never searched. Nothing is installed.

**Storage.** `<data_home>/.vault/shared-crew-tailscale/access.json` (0600), beside
the invite records, masked from every sandbox mode. A file that cannot be parsed
leaves the set unreadable: the serve path admits only the owner, and the access card
says so. A failed write drops the in-memory copy, so the next read is the file again.

### What a teammate may do

Owners: `shared_crew.teammate_access` (who a teammate is), `shared_crew.teammate_rules`
(what stays the owner's) and `shared_crew.teammate_gate` (where it is applied). A
teammate is a person a sharing path admitted
by its own check: an SSM invite guest (`is_ssm_guest_request`: the gate's `SsmGuest`
mark and an `ssm_invite` actor for that same invite), a team Crew teammate the Kiro
relay verified and this Crew's relay client handed over
(`routes_identity._relay_teammate`), or a collaborator a Tailscale membership
boundary admitted (`collaborators.is_collaborator_actor` with provenance
`tailscale_listener` on the direct listener, or `tailscale_serve`). Every admitted
person has the owner's rights while roles are off
([2026-11-01](../../decisions/2026-11-01-shared-crews-give-each-person-one-role.md)),
except the owner's own rights on a turn outside a session: in a Bot's chat a
teammate's turn is not the owner's
([2026-12-12](../../decisions/2026-12-12-a-shared-crew-teammates-own-turn-is-not-the-owners-turn.md)),
while in a session it holds the owner's turn rights
([2026-12-22](../../decisions/2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md),
the turn's marks below). So the owner gate (`source_providers.is_owner_dashboard_request`)
admits a teammate everywhere but the rules below: Bots and their Dashboards, approval
modes including Trust and YOLO, apps, updates, settings, schedules, memory and the rest
of the owner's dashboard. A teammate's dashboard socket is an owner socket, so it gets
every owner frame, the agent's question cards and the Computer Use relay frames
included. The one exception is the Computer Use live stream, which goes only to
host-owner sockets (`deliver_ws_host_owners_bytes`, [computer-use spec](computer-use.md)).

Of the Crew API's chat routes (`/v1/crew/chats…`) a teammate is served two reads
(`dashboard/crew_api_teammate.py`, `test_crew_api_teammate_chats.py`):
`GET /v1/crew/chats` and one chat's `/items`. A chat's `/stream` answers them
`403 owner_only`, so a client reads the items again for a turn's reply once it has ended.

- **Which chats.** The live chats of every person, as the dashboard shows them. An
  incognito or temporary chat, an app's, a channel's and an API turn's short-lived chat
  are not listed, and an id that is not listed is the same 404 as an unknown one. Where
  the list served each chat is kept apart from the owner's (`_teammate_places`), so an
  id a teammate was served tells the owner nothing.
- **What they carry.** Each saved row is redacted on its own, whatever the owner's
  setting. A tool call's `output` is null and its `arguments` are empty, which does not
  mean the call had none. A call's `name` is the tool's recorded name, or `tool`,
  never its title, and a refused call's `error` is `refused`: a shell call's title is
  its command. The dashboard shows a teammate more than this. Any other text of a call that holds a cut mark, its id included, is
  that mark alone. A chat title that may
  have been cut (`crew_api_chat_rows.maybe_cut`) is null. The fields the dashboard does not send a teammate (`crew_tool_data.FIELDS`) are null.
- **How long.** Each request is judged anew.

A change card asked for in a messaging channel is the owner's alone to raise and press
there ([messaging § Change cards in a channel](messaging.md#change-cards-in-a-channel)).
A person's channel identity is not linked to a Shared Crew principal, so a turn a Slack
`member` opened is refused the card operations with `channel_teammate_use_dashboard`,
and the person asks from the dashboard, where a teammate raises and presses a card as
the owner does. This is not an `OWNER_RULES` row: it names who a channel proves, not
what a teammate may do.

**The rules.** `shared_crew/teammate_rules.py::OWNER_RULES` is the one table of what only
the owner may do. A row is an action, its routes and methods, its config keys and one of
two reasons:

| Reason | Actions |
|---|---|
| A security setting: who reaches the Crew, what an agent may do, which credentials exist, which code and account the host runs with | `people.manage`, `phone.connect`, `remote_control.write`, `slack_access.write`, `connected_computers.*`, `channels.connect`, `bot_channels.connect`, `webhooks.switch`, `webhooks.connections` (reading the list is open), `config.access`, `config.security`, `security_policy.write`, `config_pending.resolve`, `bots_missing.resolve`, `credential_redaction.write`, `computer_use.write`, `data_sharing.consent`, `project_code.trust`, `app_bot_grants.write`, `owner_actions.grant` (making a standing grant; ending one is open), `owner_credentials.consent`, `members.dashboard_summary_on` (turning a page summary on; turning it off is open), `saved_credentials.write`, `yolo.acknowledge`, `change_card.widen_press` (applying a change card that widens what an agent may do; every other card, the restart card included, a teammate presses), `job_deny_rules.allow`, `routines.start` (a job that works in the owner's apps: start it, resume it, set it on Trust; the agent of a turn that runs a teammate's words is refused too, and any other job is open), `soft_confirm.allow`, `workflow_apps.allow`, `cron_secrets.grant`, `start_now.use`, `crew_backup.transfer`, `web_push.subscribe` (storing a browser's Web Push subscription; reading the public key and taking a subscription out are open), `api_access.manage`, `decision_cards_api.answer` (a teammate answers in the dashboard), `chat_questions.answer` (reading, too, a question a chat waits on, through the Crew API), `gateway_settings.access` (reading, too, the gateway-wide settings through the Crew API), `terminal.use`, `managed_environments.use`, `hosts.attach`, `gateway.cutover`, `desktop.watch`, `kiro_memory.read`, `kiro_account.write`, `pod_sign_in.write`, `subagent.steer_keeps_chat_mode` (a steer stays open; the run it steers stops following its chat's mode, since a dashboard steer names no session the run belongs to) |
| It destroys something of the owner's that nothing here can restore | `session.delete`, `sessions.clear`, `session_trash.empty`, `bot.delete`, `artifact.delete`, `artifact_folder.delete_contents`, `library.delete` (skills, prompts, steering files, agent templates, knowledge), `app_data.delete` (an uninstall with `purge_data`), `remote_crew.delete` |

An action with no row is a teammate's too. The second reason covers work and history: a
transcript, a Bot with its memory, a document someone wrote. A change that can be undone
or set up again has no row: moving sessions to the trash and back, removing a memory,
which leaves a tombstone, a schedule, a hook, a folder or a tag, and editing a
Bot. No handler lists paths of its own.

#### Adding a feature that needs a permission

1. **Start from open.** A teammate may use the feature. Register its routes behind the
   owner gate (`is_owner_dashboard_request`) as usual: it admits a teammate and refuses
   everyone else. Write nothing about teammates.
2. **Ask the two questions.** Is it a security setting, as the first row above describes?
   Does it destroy something of the owner's that nothing here can restore? If both answers
   are no, stop here. "It is important", "it costs money" and "it changes the owner's
   setup" are not reasons: a teammate can change what can be changed back.
3. **If one answer is yes, add one `OwnerRule`** to `OWNER_RULES`: the action's name
   (`<area>.<verb>`), the reason, and every route that does it, aliases and the Crew API's
   path included. A config key goes in `config_roots`. Use `held_in` only when the path
   cannot decide it. When one route does both an open thing and an owner-only one, give
   the owner-only part a query flag or a route of its own. When a body field decides it,
   the handler asks for the owner alone once it reads that field, under the row's action:
   `require_owner_dashboard_request(request, "<action>", host_only=True)`, as an app
   update does for `trustRepository`, which moves the app's trust grant. An app's own route
   gets no row, because the table names no app: it asks
   `ctx.require_owner(request, "<operation>", host_only=True)` for the same two reasons.
4. **Add its case** to `REFUSED` in `test/test_teammate_rules.py` (a `held_in` row is
   tested with its handler), and its name to the table above.
5. **In the dashboard**, wrap the control in `<OwnerOnly action="…">`, or read
   `useOwnerOnlyAction('…')` and show `<OwnerOnlyNotice />` where only the writes turn
   off: `<OwnerOnly>` disables every control inside, so a section with a search, a filter
   or a preview holds each write on its own, and a Retry that only reads stays outside it.
   The control is off until the gateway has said who is looking, and stays off when that
   read fails; the notice then shows the error. The page never decides by who is looking.

A new row or a removed one changes what a person may do, so the pull request names the
reason, and a row for any other reason is a maintainer's call.

#### Where the rules are applied

`shared_crew/teammate_gate.py::teammate_rule_middleware` applies the table to every
request on both servers, innermost, so a row holds whatever its handler checks (the
session delete routes make no owner check of their own). It answers 403 `owner_only`, in
the Crew API's error shape under `/v1/crew`, and audits the refusal under the row's
action. The owner gate reads the same table (`teammate_access.is_owner_only_for_teammates`),
so a handler that asks it gets the same answer. Outside `/v1/crew` the owner gate's 403
(`_shared_access._owner_denial_response`) repeats its `code` in an `X-Crew-Refusal`
header, and the dashboard carries that on `ApiError.refusal`: a run's job list hides on
it even when its read deadline cut the body, while a 403 that names neither (a proxy's
sign-in page) stays a failed read. Two kinds of request pass on:

* a row with `held_in`, whose handler refuses a teammate itself because the path cannot
  decide it: `routes_invites._owner_refusal` also admits this machine's own tailnet user,
  and `change_card.widen_press` has no path at all, since a card's press rides the
  settings routes every card uses (`change_cards_press_rules.press_refusal`, asked once
  before the step is admitted, so the card waits for the owner);
* `GET /api/terminal/sessions`, which answers a teammate `{"enabled": false}`, so their
  tab hides the Terminal.

`teammate_access.teammate_owns_target` names the three deletes a teammate keeps:

* a session whose recorded creator is that teammate. One with no recorded creator, or one
  that cannot be read, is the owner's;
* the Undo of a card that teammate applied that made a Bot, which removes only that Bot.
  The card records who applied it (`applied_by`), the card step admits only that person's
  Undo (`may_ask_bot_undo`), and it names the Bot before the gate asks;
* a knowledge source still `pending_confirmation` that holds no item, which is how the add
  dialog's Cancel takes back what it just added. The delete asks again under its write lock
  (409 `source_changed` once someone confirmed it) and removes no other entity.

A card's step is held against its whole plan first (`teammate_may_run_plan`): a plan with a
step the teammate may not take is refused at its first step, so it never stops halfway. A step
on a job is left to the job's own handler (`ROUTINES_START` alone, no other row with
`held_in`): the step is the teammate's own request, and only the handler knows whether the job
is a routine. So an "Update schedule" card applies for them on any job, and no card can set
Trust. The settings route's own key rule is asked up front too: `press_refusal` reads the key
of every `PATCH /api/config/kirocrew` step against `owner_rule_for_config_key`, so a card
whose plan writes a key that route keeps for the owner (a joined restart card included)
is refused 403 `owner_only` before its first write, with the
route's own reason (`teammate_access.owner_only_config_key_refusal`, which the route uses
too), and waits for the owner. It adds no rule the route does not already hold.

`PATCH /api/config/kirocrew` refuses a teammate 403 `owner_only` on a key
`owner_rule_for_config_key` covers: `config.access` is the `dashboard.shared_crew`,
`dashboard.tailscale`, `instances` and `tunnel` subtrees, the `dashboard.entry_port`
listener key, and any key segment starting `allow` or equal to `dm_policy`;
`config.security` is the `security` and `browser.credentials` subtrees, any key
segment starting `sandbox`, the keys a harness signs in with (`agent.deepseek_env`,
`agent.strands_env`, `agent.strands_providers`), whose browser logins an agent acts with
(`browser.choice`, `browser.isolation`, `dashboard.browser_local_origins`), a pod's use of
the host's sign-in (`dashboard.feature_previews.pod_host_sign_in`), and the editable keys the settings page holds back for safety,
sign-in, reach or sharing (`config_all_settings.READONLY_REASONS`:
`skills.approval_required`, `browser.local_network_access`, `agent.session_control` and
others); `data_sharing.consent` is the `telemetry` subtree. A new allow-list or sandbox key is covered by its name, and
`test_every_editable_safety_key_is_the_owners` fails a new held-back key with no row.
`dashboard.entry_port` has no rule on that route, so the route refuses the owner too,
400 `field not editable`. A `config.json` edit made outside the dashboard can carry any of
these keys, so a teammate reads the held edits and neither applies nor discards one
(`config_pending.resolve`). Nor does a teammate put lost Bots back
(`bots_missing.resolve`): the earlier settings hold old keys and tokens.

Why some rows are there. The Terminal is a UI boundary, not a sandbox, since YOLO, cron
scripts and app installs, all open to a teammate, reach the host too. The cutover (`POST
/api/gateway/live-target/cutover`) and its way back (`/restore`) choose the code every
person on the Crew runs next; a teammate keeps `POST /api/restart`, which restarts the same code. The Computer Use live
stream and the desktop agent show and drive the host's desktop, which no role can scope
yet. Turning Computer Use on lets every agent drive that desktop, so its settings and
setup are the owner's too (`computer_use.write`); a teammate reads them and keeps the
relay frames. `data_sharing.consent` sends chats or memories to a service outside the
machine (the Decision Model and its provider, the memory provider), or usage records
(`telemetry`), and
`project_code.trust` lets a folder's own skills, hooks and MCP servers into its chats:
each stays in force after the teammate leaves. `/api/memory/kiro`
reads the machine owner's own Kiro account memories. A channel connection's writes hold
the channel's token; the multi-agent channels under `/api/channels` hold none, and
reading a channel and sending through it stay open. Deleting one deletes its transcript
(`session.delete`). `saved_credentials.write` picks which stored secret or AWS profile the
agents and sign-ins use: a project's AWS profile, an MCP server's client secret, an OAuth
client, an access token a connection signs in with, an MCP store source and its key, a
deploy profile and the default one (`PUT /api/deploy/config`). A teammate still connects
with what is saved, searches every source and adds servers from them. A cron job's secret grant hands a
vault value to a job. Start now (`POST /api/chat/slots/{slot}/start-now`, §4 Start now)
trades another person's wait for the caller's. A backup holds the raw config and an import replaces it. Turning
Remote Control off shuts every person out until someone is at the host (the handler
refuses the owner too on a relayed request and on the trusted-front port, 403
`relay_remote_control_refused`, for the
same reason); reading its state stays open. A tool grant is a teammate's: "Always allow
this tool" on a card and the MCP list's switch write it for the whole machine, as the
owner's do. "Always allow" on a chat card stays a
teammate's, with one exception: on the card of a cloud command that cannot be undone it
saves a security setting (`soft_confirm.allow`), so a teammate answers that card once at a
time. An app's uninstall is open and keeps its data; `purge_data` deletes the data, so the
handler asks for the owner once it reads that field. A remote crew's delete takes its disk.

Outside the table, every route the relay refuses a remote caller by its path alone
(`kiro_relay.limits.remote_route_limit`) is the owner's: remote instances, whose routes
mint a peer's owner token; Crew's local tokens and sign-in links, the vault, an app
secret or its exchange, a webhook bearer, a built-in app's own credential mints, the
routes that write a credential (connection mints, an MCP client secret, a cron job's
secrets, the Kiro API key, the Tailscale credential and invites, the sign-in link
status) and the relay viewer; shutdown; and a path not in canonical form. Each is a credential that would
outlive the teammate's access, or the gateway process, so one table holds a teammate on
any path to the boundary the relay holds every remote caller to. `/api/cloud/*` also
refuses a teammate on a `kiro_managed_env` job.

`/api/auth/me` lists the actions this caller may not take in `owner_only_actions`, empty
for the machine owner, and the dashboard hides or replaces each one's control
(`useOwnerOnlyAction`).

Which Kiro account the Crew
runs as (`kiro_account.write`) is the machine owner's, since it decides the credit pool and Region every
session uses: in their own handlers the Kiro sign-in starts and the sign-out (`POST
/api/kas-login/device`, `/loopback`, `/logout`, `kas_login._require_machine_owner`)
and the profile change refuse a teammate 403 `owner_only`, and the sign-in status
read, poll and cancel stay open ([kas-auth](kas-auth.md)). The teammate's screens
follow the same line: an owner-only control
is hidden or replaced by an "Only the Crew's owner can …" notice
(`useViewerIsNotOwner`), never offered and then refused: Secrets, Remote Control's
Turn off, remote crew management, Channels' connection forms and `/terminal` show
the notice; Connect your phone is not offered; Voice drops the host install command;
Privacy says the data stays on the Crew's computer; People reads "Shared with your
team" and names an owner known only by machine name "Crew owner". The Kiro account
the Crew runs on is the same for every viewer, so wherever Settings > Kiro account or
the account popup names it (the sign-in header and `AccountIdentity`), a teammate
reads that the Crew runs on this account for everyone who uses it
(`CrewAccountNote`); it does not say whose. Signing the Crew in to Kiro, switching its
account and signing it out are the Crew's owner's, so there a teammate reads "Only the
Crew's owner can sign this Crew in to Kiro or out of it." in place of the sign-in
choices, Sign in again, Switch account and Sign out, and so do the lapsed sign-in notice,
a failed turn's sign-in strip, the composer's sign-in prompt and the kiro-cli row. The
lapsed notice and the lapsed card read `components.kasLogin.crew_ask_owner` ("Ask the
Crew's owner to sign this Crew in again.") in place of their "Sign in again" line, and
the kiro-cli relay row reads `components.kasLogin.crew_signed_out` in place of the
turn's text and shows them no terminal commands. They
read the same `chat_needs_sign_in` as the owner, since it is the Crew's state, but the
first-run sign-in never holds them, the top bar and phone drawer offer them no Sign in
to Kiro, and `sign_in_moves_to_engine` is the machine owner's.
Once `/api/auth/me` says the tab is not the owner's, the nav's account circle
(`AccountAvatar`) draws the teammate's own initials from its principal, or an empty
person circle while it names no one. When that owner check fails, those places say
so with Try again, and the account circle draws the empty person circle. The
principal is read only for a tab the owner check says is not the owner's
(`useTeammatePrincipal`), so the owner's view never reads it. When that read fails
with no answer yet, the account circle stays empty, never falling back to the Crew
account's initials, and those places keep the note and add a notice that the
teammate's name could not be loaded, with Try again, which reads the principal again.

The managed-environment lane never removes Remote Crew rows; a gone environment's row
is removed with Remove.

A teammate is not the owner for redaction. The owner's credential-redaction OFF
covers only what the owner alone sees
([2026-11-15](../../decisions/2026-11-15-credential-redaction-off-by-default.md)), so
`redaction_audience.request_audience`, `owner_view_for_request`, the reveal route,
the redaction switch itself, a session export's raw model context (Layer B), an
outbox download's credential scan, the agent list and catalog's masking, the cron
board's secret-grant names and the signed-in account's email ask
`is_host_owner_dashboard_request`: every choice between a raw and a scanned or masked
view is the machine owner's. A teammate's owner socket carries
`teammate_access.TEAMMATE_WS_FLAG`, which `redaction_audience.socket_reads_as_owner`
reads: the hub's fan-out, its awaited owner deliveries (`deliver_ws_owners`: question,
change and guide cards), the connect snapshot, the browser-live snapshot and the
subagent replay all send it every frame redacted in full while the switch is off.
A chat reply's slices and a native sub-agent card's text slices reach such a socket
through one stream redactor per slot or card instead, so a credential cut across two
slices is read whole (`redaction_audience.for_socket`); a card's stream is seeded
from the card's text so far on a socket that joins while it runs, ends at its
done frame, or at its slot's `chat_done` when it holds nothing, and a snapshot of the
card leaves it running. One join seeds at most 160 000 characters of running cards'
text (`_MAX_SEED_CHARS_PER_JOIN`), so a join costs the loop some 50 ms however many
cards run. A card whose text does not fit, or that the socket withheld at the
per-socket bound of streams, stays withheld there until its done frame, which carries
its result: the card and its snapshot still show, without its live text.
The same edges hand a teammate the plain copy of a chat the host could not start
for want of an OS sandbox, whatever the switch reads: no backend
(`SandboxUnavailableError`) or a launcher that failed as the agent started
(`AcpSandboxInitFailed`). That row's text is the machine owner's runbook for the
host (the probe's errno, the kernel sysctl, the OS family, the launcher's stderr,
`kirocrew service install`, the owner's config key), so `_on_error`, the ACP error
card and the background-start stop row type it: `meta.code` `host_sandbox_unavailable` with the
failure time `meta.at` (and `meta.retryable` for a momentary refusal, which a
user-namespace cap read as 0 is not: it is reported transient, yet only the owner
can fix it), and the
content prefix `host_sandbox_unavailable: `, which the chat SSE stream carries
since it sends no row meta. An error row a build without that typing stored is
read as the same row when its content holds either raiser's fixed wording, "Sandbox backend unavailable" (every `SandboxUnavailableError`) or
"sandbox failed to initialize, so the agent process could not start"
(`AcpSandboxInitFailed`), wherever it sits: the whole row, behind the card's lead,
or as the last error of the background-start stop notice. A transcript from before
still reaches a teammate as the one line. `_on_error` looks for the refusal in the cause chain
before its capability arms, so one wrapped in a `CapabilityError` or
`CapabilityStartupError` is typed too. `dashboard.host_sandbox_refusal.for_non_owner` replaces
such a row's content with one fixed line and drops its gateway-notice meta for
every reader who is not the machine owner: on a non-owner socket (`for_socket`),
the status stream (`for_reader`), the chat SSE stream (`SseEvents`) and every JSON
buffered response body of a non-owner request (`redaction_audience_middleware`),
whatever its content type: one JSON document or JSON lines (an archived transcript,
`/api/session/archive/{name}`), and a body the handler gzipped
(`conditional_json_response`), which is read decompressed and sent gzipped again
with an `ETag` of the scrubbed body. The
audience is the host-owner split above (`is_host_owner_dashboard_request`, and
`redaction_audience.socket_reads_as_owner` for a socket), never the owner gate,
which admits a teammate. The owner's socket, stream and reads keep the whole
diagnostic, and the persisted row keeps it. A session export (`GET
/api/chat/slots/{slot}/export`, either format) carries user and assistant turns
only, so no reader's file holds the row. Session search (`history_search.py::_iter_message_texts`, the one source of the search fold and its snippets) and the
session-list preview (`last_message_info`, the `preview` of `GET /api/sessions?preview=1`)
skip the row for every reader: neither string carries a row type to redact by.
The machine owner is never a teammate, whichever path they came in on: the owner on
a tailnet path carries a `tailscale_*` actor too, and keeps the Terminal.

A task run's planning sandbox refusal is stored nowhere. `POST /api/taskrunner/plan`
shows its text to the machine owner alone (`host_sandbox_refusal.plan_error_text`) and
gives anyone else the ordinary plan error.

A teammate keeps their own identity: `request["user"]` stays their subject
(`ssm:<invite>`, `relay:<id>`, `tailnet:uid:<id>`) and the published actor stays
their principal, so every audit row and attribution names them, never the owner.
`is_host_owner_dashboard_request` is the machine owner alone; it tells the two apart
where the difference is a fact about who is at the machine, not a right:
`/api/auth/me`'s `owner_ok` (so the host's first-run chapters open only in the
owner's tab) and the decide-by-id form of a tool approval, which only the owner's
browser sends (a teammate's card always names its request), and the YOLO
confirmation acknowledgement kept on the gateway (`GET`/`PUT /api/chat/yolo-ack`),
which is the machine owner's; a teammate keeps the per-browser copy. The same check
writes a dashboard turn's owner mark (`_directive_owner_origin`, read back as the
slot's `_turn_owner_sent`), which only the crew-scoped session read and `crew=`
dispatch accept, so those stay the owner's everywhere. Beside it rides the teammate
mark (`_directive_teammate_origin`, from `teammate_passes_owner_gate`, read back as
`_turn_teammate_sent`), through every seam the owner mark crosses: the send, queue
and steer paths, the queue edit, regenerate, rewind, the steer take-back and
requeue, the drain (every consumed entry the owner's or a teammate's) and the
recovery requeue; never persisted. The turn's entry adopts it only for a user-sent
turn in a session, never in a Bot's chat (`background_tasks.is_bot_slot`) nor a
session a Bot opened on any template (`bot_worker_cap.runs_as_bot_or_unresolved`), and
`deny_override.turn_is_owners` reads either mark (and `opener_is_outside` reads a
teammate's text in a session as the owner's), so in a session a teammate's turn
gets the deny-rule override card, the YOLO and Trust answers, "Always allow" on a
confirm card and Approve-for-me as the owner's does; a teammate's steer into such a
turn keeps them (`deny_override.teammate_steer_keeps_rights`) and still marks the
job wake, while any other steer that is not the owner's (a cron's `ctx.notify(steer=True)`
included) ends them for the rest of the turn, as it ends the owner's. A teammate's Trust or YOLO pick in a session is owner-set
(`slot_approval._teammate_outside_session`). The All chats press and the new-chat
default's save are the owner's and an admitted teammate's, from anywhere the owner gate
admits them, since the owner-only table names no row for either
(`dashboard/teammate_writes.teammate_admission`): each write asks the admission again
under the config lock, the audit names the teammate (`dashboard:all_chats:<subject>`,
`dashboard:default_approval_mode:<subject>`, recorded by the worker that wrote the file),
and a drop of the old-YOLO move whose default never landed is put back under the All
chats lock unless something changed it since, with a boot mark it turned away
meanwhile (`yolo_migration.restore`), and run this boot if it is owed. A press runs whole
once begun (a cancel waits for it), keeps the first no its admission check gives
(`_Press.check`), and each scoped or gateway grant clear it reaches asks that check in
its worker right before the grant ends; a clear it stops refuses the change before any
chat's flag moves, so no live grant is left with no chat naming it.
A session a Bot opened loses that mark once a person picks its mode by hand (Trust,
Trust reads or Normal from its own pane, or a card's Trust: `slot_approval`,
`slot_approve`, `permission_prompt` among others), and from then on both presses reach it as they
reach any chat the owner drives; a Bot's own chat never is. A Kiro Workflows run a
teammate's turn starts takes the chat's mode only while they are admitted
([kas-workflows](kas-workflows.md), step 8; `router_base.HeldOrigin`). A sub-agent run a
turn that runs a teammate's words spawns names them (`SubagentInfo._spawn_senders`, from
`deny_override.spawned_child_senders`, carried for a queued member, a follow-up and a
retry): it follows the chat's mode, and keeps its inherited "auto", only while each is
admitted (`answering_mode.run_follows`, which every reader of the run's flag asks), and a
revoke ends its flag and re-derives each session's stored approval policy
(`routes_invites.drop_revoked_grants`). A retry of any turn names every teammate whose
words it ran (`turn_ledgers`), the owner's turn included, but a person-sent turn that
lost the teammate mark retries with none.

Where a teammate's rights are kept, and what ends them. The rights are the owner's turn
rights: YOLO, the deny-rule override card, "Always allow", Approve for me, the calls only
a person may answer, and a run's or sub-agent's following of the chat's mode. An
in-Crew revoke or an SSM removal ends each at its holder's next read
(`test_teammate_rights_end_table` pins each row's reader). The chat's own Trust and a
channel's Trust answer ordinary calls of any turn in the chat, whoever sent it, as on
main; a revoke does not change that, and nor does a restart, after which a workflow run
with no record counts as a channel's.

One rule, kept in `shared_crew.turn_sender`: a turn or run rests on everyone whose
words reached it, the list travels whole through every handoff, a refused or undelivered
text adds nobody, and a stored mark never stands in for the live check
(`turn_sender.rights_hold` at each call). `test_teammate_rights_sequence` plays random
short orders of sends, steers, queues, Continues, retries, revokes and re-admits against a
plain model of the rule, and replays the orders that found each gap.

Through a restart nothing new is kept:

1. After a restart, restored work (a sub-agent run's continuation, a queued sub-agent row,
   queued chat text) asks only when the chat's saved participants list names someone
   besides the owner. An empty list, no list and no chat answer as on main, with the
   preview on or off. Nothing changes before a restart.
2. A teammate's words that could be noted nowhere (a closed chat, a run with no chat) are
   refused before they go, so a list that names nobody else holds no teammate's words.

The chat is the one that started the run's spawn tree, and its conversation's first run's,
read up the run records (`deny_override.continuation_senders_known`); the list is read by
`turn_sender.may_hold_teammates`: someone there besides the owner, an entry or an id,
or a list that cannot be read, and it asks. The owner is every id
`owner.owner_principal_ids` names, and with the preview off also a Tailscale login
`dashboard.tailscale.allowed_logins` names, which is how main lets the owner in then,
read from the config watcher's in-memory snapshot (no snapshot asks). A run record that
cannot be read or is gone, or a closed chat's saved list that cannot be read, is unknown: it asks, is not kept, and is
read again on the next continuation. A queued member a restart brings back for a chat
this process does not hold rests on `turn_sender.UNNAMED`, and its conversation is not
marked as started here.
Every path that brings a teammate's words to a run with no row of theirs in its chat adds
them to that list, and saves it, before delivery (`deny_override.note_asking`: a run's
steer, follow-up, retry and continuation, a spawn by API (from a workflow step, in the
chat its run started from), a workflow's launch (a rerun's in the prior run's chat), each
Kiro Workflows route that sends a run a teammate's words or orders; a failed save, a
closed chat, no chat or a sender who cannot be named delivers nothing,
`teammate_note_unsaved`, except a Kiro Workflows pause, cancel or delete, which goes with
its reason dropped). Every route notes through `deny_override.note_or_refusal`, which also
answers 403 `teammate_access_ended` for a teammate whose access ended while the note
saved, ahead of a failed save; a target the route refuses anyway (a missing or finished
run, a run nobody here knows, a Kiro Workflows run the router does not hold at all
(`holds_run`), an answered question, a rerun of a run that is gone) is refused
as the route refuses it, noting nobody, and a route rechecks what its own wait could
change before the effect (a Kiro Workflows start: the chat still open, no Pause all). Every write a teammate causes after a lock or an await (a chat's own pick and Approve
for me, the one tool-grant writer a card's "Always allow this tool" and the Settings list
share, a card's answer, a new chat's seed, the Kiro Workflows router's answer to an
approval or a question) asks `deny_override.teammate_still_acting` at the write: the
config file's lock for a grant (whose success the writing worker audits), the runtime's
write lock right before a Kiro Workflows answer's frame is written. What a written answer
changes happens once the pipe took the frame, before the drain (`on_written`): its notice
ends, an outside answer changes whose the run is, and the answer's step grants are kept
unless an outside answer came while it waited; a refused answer leaves its prompt and
notice to the owner, and its logged decision uncorrected (#60001). Their access
is live and the session they act from is still open and one. A pick asks it before it
takes its place in the pick order and again at the grant write (`apply_approval_mode`'s
`admitted`, the YOLO arm included). A saved participants entry, dropped id or dropped
count that cannot be read counts as one more dropped person, which the next save keeps.
A retry saves its note before it admits the child it starts. A steer into a run is noted
on, and delivered to, the run the route reads once the note is saved (409 `run_changed`
if another holds the id by then), and a steer that does not keep authority ends every
earlier yes to a call the run asked for right before its text is handed to the provider
(`steer_run`'s `before_delivery`). An ancestor whose run record cannot be read refuses a
teammate's words as `teammate_note_unsaved`. A sender with no entry in the list is added by the principal id
`turn_sender.sender_of`'s `provider:subject` keys (`turn_sender.note_senders`), which the
byline counts in its "+N"; past the list's 32 entries and 256 kept ids
(`participants.MAX_PARTICIPANTS`, `MAX_DROPPED_IDS`) a sender adds to its plain count,
which asks after a restart too, and the words go. A Kiro Workflows run's end that reaches a chat adds its
senders so; one whose senders cannot be named starts no observe turn there. Differences
from main for a teammate: a Kiro Workflows resume of a run whose chat is closed is
refused, and a pause, cancel or delete there drops its reason text. Limits: a teammate who
wrote or steered in the chat, a refused steer included, makes its continuations ask after
a restart; a workflow run's end is saved at the chat's next flush, not before the text;
a saved list that cannot be read asks until the chat is saved again, which rewrites it.
As on main, a chat from before the list shipped, where a teammate once wrote, keeps the
mode after a restart.

| Kept in | Reader | Owner lowers the mode | Restart |
|---|---|---|---|
| turn, queue entry, retry | `turn_is_owners`, `turn_follows_chat_mode` | next call | queue read back takes no mode; where a teammate wrote it rests on `turn_sender.UNNAMED`, never admitted |
| steer | `contributors_admitted` | next call | ends with the turn |
| refused steer, into a turn or a run | takes back only its own senders and mode change (`turn_sender.steer_refused`, `run_steer_refused`); one the client may still run counts as reached; a steer past refusal folds into the turn's or run's state (`steer_settled`, `run_steer_settled`), so only open deliveries are held | nothing to end | nothing kept |
| Continue, Regenerate of a row | the row's senders (`turn_sender.of_rows`, `of_row`) on the new turn | next call | the row's `teammateWords` mark with nobody named: rests on `UNNAMED`, no mode |
| sub-agent, its follow-ups, steers, retries | `answering_mode.run_follows` | stored policy re-derived | flag not kept: no mode |
| sub-agent continuation, a follow-up after a steer | the asker's, the run's senders at dispatch and its conversation's, a dismissed run's included (`of_follow_ups`, `of_conversation`); kept whether or not the run follows | stored policy re-derived | the chat's participants list: someone besides the owner, or unreadable, no mode; no list or no chat as on main |
| workflow run, channel run | `router_gate._run_origin` (`HeldOrigin`) | next step | no record: a channel's, as for every run |
| dynamic workflow run | `RunLaunch.follows_now` | next call | follows nothing |
| job wake | `wake_withholds_grants` | never had rights | never had rights |

Each kind of work keeps its own Stop. A removal outside Crew is not in the table: nothing
in memory sees it (#57644, below).

`/api/auth/me`'s `teammate_admitted` (the owner gate's own test,
`teammate_access.is_shared_crew_teammate`) tells the chat menu to offer a teammate in a
session the chat's own YOLO row (`useChatYoloGate`), and an admitted teammate anywhere
the "Change default mode" link and Settings' Default Approval Mode row with its "Apply to
open chats" switch (`useCanSetApprovalModes`). The trust-default tip stays the owner's.
A teammate's turn names who sent it (`_turn_teammate_who`, `turn_sender.Senders`),
carried through the queue, steers, retries, the drain, a Continue and a Regenerate beside
the mark (a row's senders are kept in memory by its `mid`, `_ChatSlot._row_senders`; the
row itself carries only `teammateWords`, since rows reach every collaborator), and
`turn_is_owners` and `turn_follows_chat_mode` ask `turn_sender.still_admitted` at each
call, from memory: the SSM invite store's copy and the live Tailscale overlay's
revoked logins. A revoke during the turn ends its rights from the next call (the deny
rule refuses it, as before); a mark with nobody named, or a check that cannot answer,
gives none, and the owner's own turns are never asked. A teammate's words that enter
a turn someone else opened (a steer into a conductor's turn, a drained batch, a retry
of such a turn) name the teammate too (`_turn_contributors`), and
`deny_override.contributors_admitted` ends the turn's mode once one of them lost
access. A sub-agent's call reads its parent turn's answer; a spawned child of a
teammate's turn is never vouched for by it (the turn marks the job wake). Nothing in memory records a
person removed outside Crew (the Tailscale console) or a relay grant withdrawn, so
those keep the rights until the turn ends, and a workflow run or sub-agent their turn
started keeps the chat's mode for its life (#57644). Outside a session a teammate's message opens a turn that
does not follow the chat's mode (`deny_override.turn_follows_chat_mode`). A
teammate's new chat in a session starts on the saved default as the owner's does
(`chat_default_mode._teammate_seeder`: live access checked, the seed audited as
`chat_default_mode:<subject>`). The trust-default tip stays the owner's alone:
`TrustDefaultTip` shows only to a viewer `/api/auth/me` answers `owner_ok` for.
This is the recorded decision
`docs/decisions/2026-12-23-a-teammates-new-chat-in-a-session-opens-on-the-saved-default.md`,
which supersedes the 2026-12-22 entry's sentence keeping the default to the owner's own
chats. Kept the owner's, with
the reason: the owner mark (`_directive_owner_origin`), which only a crew-scoped
session read and `crew=` dispatch read (other crews' sessions); the gateway-wide YOLO
scope and its migration, the narrower "Always allow" tiers and the YOLO
acknowledgement, which reach Bot, app, cron and channel chats outside any session;
and a dashboard steer of a sub-agent run (`deny_override.asked_work_follows`), which
names no session the run belongs to, so a teammate's steer still ends the run's
following of its chat's mode. `test_teammate_session_turn_rights` walks the source so a seam that
carries the owner mark without the teammate mark fails. A messaging allowlist
link, an app token, an internal caller, a widened-bind tailnet peer (attribution
only) and an Unknown actor are not teammates. The SSM and Tailscale paths exist only
while the Shared Crew preview is on; a relay teammate is the team Crew's own access
path, granted by the control plane, and does not wait on the preview.

### Tailscale invites

The owner invites a teammate in one step: emails, or a link, with an optional alias
and avatar. An address with an invite still waiting gets that invite back, not a second
one (`create_invites`, compared case-insensitively). Every invite row carries
`transport` (`tailscale`), and a People row of a current member carries `member.invite_id`,
the newest invite they came in by (a re-invite accepted from the same account moves it) (`decorate_people`). `sync` deletes a waiting invite only if it was made before its address's member joined. Crew calls Tailscale's device-invite API, and when the teammate accepts it
learns their real Tailscale login and admits it. This replaces a separate member list
and a hand-edited trust list (`shared_crew.tailscale_invites`,
`shared_crew.routes_invites`).

**Credential.** A user-owned Tailscale API access key (`tskey-api-...`), made by an
Owner, Admin or IT admin. An OAuth-client token cannot create or resend device
invites (the share belongs to a user), so no OAuth path exists. The key is entered
once through `POST /api/shared-crew/tailscale/credential` and stored in a dedicated
`SecretVault` at `<data_home>/.vault/shared-crew-tailscale/`
(`shared_crew.tailscale_invite_store`); never in `config.json`, never logged, never in
a response. The status read reports `connected`, the tailnet name, the key's
`expires` (from `GET /tailnet/-/keys/{keyId}`) and `key_expires_soon` (within 7
days) or `key_expired`. `DELETE .../credential` removes it.

**State file.** Invites, members and display records live in `invites.json` beside
the vault. A missing file reads as empty and the first update creates it. A file
that exists but cannot be read, decoded or parsed still reads as empty for display,
but `update_state` raises `StateUnreadableError` and writes nothing, so the action
fails instead of rewriting the file from an empty state.

**This machine's device.** `connect` matches the local daemon's `Self.PublicKey`
against `devices[].nodeKey`, then `Self.TailscaleIPs` against `devices[].addresses`,
and keeps the `nodeId`. Never by name; no match refuses `device_not_found`.

**API calls.** Only to `https://api.tailscale.com/api/v2`, basic auth with the key,
redirects refused (`shared_crew.tailscale_api`):

| Call | Use |
|---|---|
| `POST /device/{id}/device-invites` | body a JSON array of `{email?, multiUse, allowExitNode}`; `allowExitNode` is always `false`, `multiUse` is `false` unless the owner turns on a reusable link (email invites are always single-use) |
| `GET /device/{id}/device-invites` | read back each invite's `accepted` and `acceptedBy {id, loginName, profilePicUrl}` |
| `POST /device-invites/{id}/resend` | Resend; Tailscale allows one per minute |
| `DELETE /device-invites/{id}` | Revoke; a 404 counts as already gone |

**Accept.** `sync` runs when the owner opens People (at most every 15 s) and from a
gateway poller while any invite is pending (60 s, doubling on failure to 15 min, never
sooner than a 429's `Retry-After`; a backed-off sync makes no call). Each newly
accepted invite binds `acceptedBy.id` (the stable Tailscale user id) to `loginName`
and the invite's alias and avatar, adds the login to
`dashboard.tailscale.allowed_logins` with `enabled` and `trust_identity` on and the
machine owner's own login kept (`shared_crew.tailscale_allowlist`), and grants it
live (`dashboard.tailnet_live_allowlist`, read by `tailnet.login_allowed`). The first
accept that turns identity trust on runs one config-watcher cycle before it answers, so
the running gateway's trust already carries it (`dashboard.tailnet_live`); it reports
`restart_required` only when no watcher runs in the process. The accepting login is used even when it differs from
the invited email: Tailscale lets an invite be accepted from any account. An invite
made in the admin console that Tailscale reports accepted is admitted the same way. An
unaccepted invite Tailscale no longer lists is dropped. Each sync also deletes, at Tailscale
and in the store, every email invite nobody accepted whose address is the login of a current
member (`tailscale_invites._resolve_waiting_for_members`): Tailscale lets any account accept
an invite, so it would only leave a second door open. A failed delete is retried by the next
sync; a removed member resolves nothing, so inviting them again stays a pending invite. Live access is granted only
after the membership write is durable, so a revoke always finds the person. A reusable link stays due for a
sync after its first accept, so each later person who accepts it is admitted.

**Display only.** Alias (printable, 64 characters) and avatar (PNG, JPEG, GIF or
WebP by magic bytes, at most 256 KiB, named by digest, served same-origin with
`nosniff` and a sandbox CSP) never decide access. The avatars folder
holds at most `MAX_AVATAR_FILES` (512) files. A full folder first deletes pictures no
invite, member or display record shows and that are over an hour old (a draft may
still save a newer one), then refuses a new upload with `avatar_limit`. A replaced
picture is never deleted at once.
People rows whose provenance is a
verified tailnet peer show the alias and avatar bound to that login; a session
creator read back from stored attribution never borrows one.

**Revoke.** Delete the invite at Tailscale; for every person it admitted (each one
who accepted a reusable link), take every login they came in under out of the set and
the config mirror (never the machine owner's own), refuse them live and close
their dashboard sockets (Who gets in). Revoking an accepted invite is assumed
to end the share (Tailscale's sharing guide says so; the API schema does not); Crew's
own refusal holds either way.

**Owner gate.** Every route but the avatar read requires a dashboard user, a
non-restricted session, `is_owner_dashboard_request`, and a viewer who is the local
operator, the owner proved by the direct listener's `whois` (`auth_owner_whois`), or
this machine's own tailnet login, so an admitted teammate cannot invite or
revoke. An upstream Tailscale failure answers 502 `tailscale_<code>` (429
`tailscale_rate_limited` with `Retry-After`), never 401.

**Without a key.** The dialog links the admin console's
Machines page; nothing else changes.

**Audit.** Every connect, create, resend, accept and revoke writes one SEL
`shared_crew.invite.<op>` record with the actor, `email_sha256:<16 hex>` of the
invited email (never the address) and the outcome.

Share link. While the direct tailnet listener is active, People (`network` mode) and
the phone dialog show its plain URL in `capabilities.tailnet_direct.urls` order
(`tailnet_direct.direct_urls`): the IPv4 tailnet address first, which needs no
MagicDNS, then `http://<magicdns-name>:<port>/`, then the IPv6 address, with a copy
button (`TailnetDirectLink`). The URL carries no token.

Invite message. Tailscale writes the invitation email and its invite API takes only
`{email?, multiUse, allowExitNode}`, so the Crew address cannot ride in it. After an email
invite the dialog says so in one line and offers the copyable message, which carries the
direct listener's links (`CopyInviteMessage`, the same `capabilities.tailnet_direct.urls`
source as the share link; never the `tailscale serve` address, which needs a token, and
never a token). With the listener `off` there is no link to send: the line names the
**Direct tailnet link** setting in Advanced instead, and no button renders. `unavailable`
means the setting is already on and the listener could not start, so the line says there is
no direct link right now and does not ask for the setting. A gateway that reports no
`tailnet_direct` at all shows neither.

The phone dialog keeps its token-carrying QR and sign-in link under an Advanced fold
for devices without Tailscale. People adds the device-owner caveat under the list,
and the empty state for an unprovable serve connection (`platform_unprovable`, `daemon_same_user`) points at the direct link.

### AWS SSM invites

Release gate: the same as the direct tailnet listener. Without
`KIROCREW_SHARED_CREW_PREVIEW=1` (or the owner's stored choice) `ssm` reads as off,
the SSM routes answer 404 and no SSM port is bound.

AWS Systems Manager (SSM) Session Manager reaches the gateway as a plain loopback
connection with no forwarding header, the shape of the owner's own browser, and the
AWS caller is not visible to the gateway. So SSM sharing does not trust the network:
the owner's Crew invite names the person, and the transport is kept apart from the
owner's by its port.

With `dashboard.shared_crew.ssm` on (default off; only a literal `true`), the gateway
also binds `127.0.0.1:<ssm_port>` (`ssm_port`, default 5477, 1024 to 65535; the
dashboard port is refused, `port_in_use`) after the dashboard port, when it finds
this machine's managed-node id: `KIROCREW_SSM_TARGET` (an `i-` or `mi-` id, with
`KIROCREW_SSM_REGION`, `AWS_REGION` or `AWS_DEFAULT_REGION`), else IMDSv2
(`shared_crew.ssm.read_imds`, 1 s timeouts, resolved once at start). Without one the
listener does not start (`no_target`). Nothing reads or writes the user's AWS
configuration, credentials or profiles, and no process is started. The result is recorded by `ssm.note_listener` and reported as the
`ssm` setup path (`available` while active, else `unavailable` with `not_configured`,
`no_target`, `port_in_use` or `bind_failed`). An enterprise `dashboard_origins` policy that
does not name the two SSM origins is a ceiling (`ssm_gate._origins_permitted`, audited as
`ssm_listener`): the listener stays off with reason `governed`, nothing is bound, and the three `/api/shared-crew/ssm` routes answer 404.

The SSM origins are never added to the `allowed_origins` set every listener shares: the origin check adds them per request, and only for a request that arrived on the SSM port (`origin._ssm_origins_for`), so a local process squatting that port on the other loopback family gains no cross-port CSRF reach into the dashboard.

**The invariant.** A request is an SSM request because of the local port it arrived
on (`SsmGate.owns`: loopback address and the SSM port), never because of anything it
says. `token_auth_middleware(ssm_gate=...)` hands every such request to
`ssm_gate.admit` and it never enters the token flow:

| Check | Refusal (403, `code: ssm_refused`) |
|---|---|
| `X-Internal-Secret` header, or a strict internal path | `internal_path` |
| No valid invite cookie (a malformed one included, whatever bytes it holds), or a revoked or wrong invite | `not_invited` |
| A valid invite | none |

A guest's open page learns of a revoke from the same refusal: once its WebSocket is
closed, `useDashboardHealthProbe` reads `ssm_refused` from `/api/status` and reloads, so
the guest sees the "You can't open this Crew" page and not the gateway-offline notice.

A dashboard token, cookie or app token on this port means nothing. An admitted
request is the dashboard user `ssm:<invite id>` (never the owner subject), carries
`auth_ssm` and `auth_ssm_guest`, and its Shared Crew actor is `human` with provenance
`ssm_invite`, keyed by the invite id (`identity.ssm_principal`). `origin.is_ssm_request`
reads the marker, `origin.is_direct_local_request` answers False for it, the bearer-link
mints (`_caller_bounds`) lend it no lifetime, so it cannot mint a token that outlives a
revoke or works on the dashboard port, and `test_ssm_loopback_trust_sites.py` lists every place that trusts a loopback peer
address and fails when a new one is not classified.

An admitted guest is a teammate (§2 What a teammate may do): the owner gate admits
them on every route but the Terminal's, and they keep the `ssm:<invite id>` subject
and the `ssm_invite` actor throughout. An app's own pages still do not run over
this listener (an app web origin serves only a direct local request), so a guest
manages apps but does not open their pages; `GET /api/apps` answers an SSM request
that is not a guest's with an empty list. The managed-venv update's host-approval
step (`/api/update/approve`) stays host-local.

**Invites** (`shared_crew.ssm_invites`). The credential is `<invite id>.<secret>`. The
store (`<data home>/.vault/shared-crew-ssm/invites.json`, owner-only, masked from every
sandbox mode) holds only the id, alias, creation time, first-use time and the SHA-256
of the secret; the credential is returned once, by the create route. The store is
read once when the listener starts, so a request answers from memory. A missing file
reads as empty; a file that exists but cannot be read or is not valid JSON logs one
warning naming it and admits no invite, and a create reads it again rather than rewrite
it from the failed read (503 `ssm_invites_unreadable` while it still fails). At most 64
live invites. The first request carrying `?ssm_invite=` sets the `mc_ssm_<port>` cookie (keyed by the port the browser connects to, so two Crews never share one)
(`HttpOnly`, `SameSite=Lax`) and redirects to the same URL without it
(`Referrer-Policy: no-referrer`); that first use sets `joined`. Revoking removes the
record, so the next request fails, and a response still open is closed within
`REVERIFY_SECS` (15 s); the revoke route also closes the person's open dashboard
sockets. There is no expiry: a link is permanent until revoked and one link is one
identity. The command names the custom Session document `Kiro-Crew-Shared-Crew-<port>`
(`ssm.session_document`), which fixes `portNumber`, and the guide tells the owner to
create that document and allow `ssm:StartSession` on it alone: the AWS-managed
port-forwarding document can forward any port and a shell document is already
host access. A test reads the guide and checks the command names the same document.

**Owner routes** (`shared_crew.routes_ssm`, the invite routes' owner gate; 404 without
the preview): `GET /api/shared-crew/ssm` returns `state`, `reason`, `port`, `target`,
the `command` a teammate runs (`aws ssm start-session --target <id> --document-name
Kiro-Crew-Shared-Crew-<port> --parameters localPortNumber=<port>`,
built as an argument list from validated parts), `local_url` and `invites`
(`id`, `alias`, `created_at`, `joined`, `principal_id`, never a secret).
`POST .../ssm/invites {alias}` makes an invite and returns `invite`, the one-time
`url` and the command; it needs the listener active (409 `ssm_not_active`) and the
first-share acknowledgement (409 `first_share_ack_required`; one acknowledgement covers
both transports, and an SSM invite counts as access for it), and is limited to 64
(409 `ssm_invite_limit`). `DELETE .../ssm/invites/{id}` revokes. Create and revoke
write one SEL `shared_crew.ssm_invite.<op>` record. `local_url` and the invite `url`
name `http://127.0.0.1:<port>/` (`ssm.local_url`), the one loopback address the
Session Manager plugin's forward listens on; the listener still serves both SSM
origins, so a `localhost` link already sent keeps working.

**UI.** SSM is a tab of the one Invite dialog, beside Tailscale, and the tabs appear
only when both transports are on (`InviteDialog`). The tab is a status line (the
listener's reason and a guide link when it cannot start) and the same name field and
**Make link** button as a Tailscale link invite, behind the same first-share
confirmation (`useFirstShareGate('ssm')`, whose audience and stop-sharing lines name
SSM). An invite nobody has opened is a row under Invites in the People list
(`waitingSsmInvites`, "Created {date}", "Link not shown again" when this page did not
copy it) with Revoke; once `joined` and the person has a row, the row carries the
Remove button (`ssmInviteFor`; the one `RevokeControl`, worded the same for both transports). A joined invite whose person this gateway has not seen since
it started stays listed so it can still be revoked. The invite message ends with the
guide link.

## 3. Session attribution and records

`SessionAttribution` is stored under the metadata-line key
`SESSION_ATTRIBUTION_META_KEY` (`attribution`). It is not `created_by`, which already
names the creating slot key. It is write-once: `keep_creator` returns the stored value
whenever one exists, so a later message by someone else never changes the creator.

The slot holds it on `_attribution` (`attribution.slot_attribution`).
`attribution.stamp_creator` records the creating actor where a session is
created, a person's fork included; `stamp_creator_if_fresh` records the sender of the first accepted user
message of a slot no creation path stamped, and only when the slot holds no user
turn yet. A stored session that names no creator stays so, and it
puts no command to run oneself in the decision tray. The metadata codec's `attribution` row writes it on both save forms and
reads it back on every hydration purpose. No writer lists the key as owned, so a
save that does not write it carries the stored value through
`history.carry_unowned_metadata`, and the whole line is replaced atomically by the
existing full save.

Missing human attribution is displayed as Unattributed on every surface (session
list, filters, bylines, People, decisions and presence). Storage keeps the
`unknown` principal kind and the `p_unknown` id; nothing is rewritten.

A session with no `attribution` key reads as `legacy_missing`. A persisted one
was made before sharing existed, so it is the owner's: its public attribution's
`creator` is the owner principal (`owner.owner_principal`, labelled with this
machine's name) while `availability` stays `legacy_missing`. This is display only.
A legacy session that names a trigger keeps the trigger and no person. Two legacy
values stay Unattributed instead (`attribution._owner_fallback_for_slot`,
`_owner_fallback_for_meta`): a live slot nobody has stamped yet, and a
channel-origin session (a `channel_origin` flag, a live channel session key, its
persisted filename-stem spelling, the pre-migration bare Slack `thread_ts` stem, or
a `linked_session_key` in any of those shapes), which a teammate may have started
on Slack or Discord. With the runtime fabric on, so does a session another session
opened (`created_by` names one: `session_create`, `work_dispatch`), so a worker reads
the same before and after a restart, in the history list and once reopened from it. A
reopen does not take `created_by` back as ownership; its label, and the trigger it
names, then come from the claim on `_saved_created_by` (`attribution._creator_claim`),
which no gate reads. The session
list's `mine` filter includes legacy sessions for the owner (under any of the
owner's ids, `owner.viewer_ids`), `unattributed` excludes them, and People counts
them to the owner.
It stays legacy: the codec never writes a legacy value back, no stamp replaces it,
and nothing back-fills it, least of all from the current viewer. Attribution was on
but no principal could be established reads as `unattributed`. A damaged attribution
object, or a torn metadata line, reads as legacy, because authorization never reads
it and a damaged record may only lose its label. Keys inside the attribution object
this build does not know are kept (`extra`) and written back.

The metadata line is a file an agent's own tools can write, like `created_by`.
The creator is therefore a label for discovery, never an input to an access
decision.

Browser-bound copies use `attribution.public_attribution`: availability, creation
time and `Principal.to_public_dict` (id, kind, display; no issuer or subject).
The slot payload (`slot_projection`) and every session catalog row
(`history_search.SessionCatalogProjection.list_sessions`) carry it as
`attribution`.

A message's author rides in the message `meta` under `MESSAGE_AUTHOR_META_KEY`
(`author`), in the public principal shape plus the principal's `provider`
(`attribution.author_stamp`; no issuer or subject), stamped by the server when it accepts
the message (`attribution.stamp_message_author`). Rows stamped before the provider
was recorded have none. A client-supplied `author` key is
discarded at ingress and overwritten at the stamp. Every other live user row an
authorized request's handler appends (regenerate, rewind, task-runner hand-offs, the
OpenAI shim) names that request's actor (`attribution.with_request_author`, bound by
`identity.publish_actor` to the request's own task, so a turn the handler starts never
inherits it). Channel rows name the bounded Unknown principal and automation rows the
automation principal (`stamp_principal_author`). A message written before authors
reads as Unknown (`attribution.message_author`).

Who may edit a message. Edit & Resend (`POST /api/chat/slots/{slot}/edit-resend`)
and rewind (`/rewind`) rewrite the session for everyone in it, so only the message's
author may do either (`edit_rule.may_edit`, called by both handlers under the slot
lock after the app 404s and before any mutation; a refusal is 403 `{error, code:
not_message_author}`). The editor writes as `owner.viewer_ids`. A row by a person
(`human` or `machine`) is that person's. A row with no author, an Unknown or damaged
author (a channel row, a merged queue row) or an automation author is the owner's,
and an app may also edit a row its own principal wrote. With the preview off only a
pair where the editor or the author is a relay teammate (`routes_identity._relay_teammate`;
an author stamp whose `provider` is `kiro`) is judged, so the owner's own paths are never
refused there, and a row stamped before the provider was recorded never reads as a
teammate's. This is the one decision that reads a stored author, and it reads it ONLY
to refuse: every outcome is one this build allowed before the rule, so a forged stamp
can at most give the edit back to someone it was already allowed to. The dashboard
hides the pencil, double-click and Cmd/Ctrl+Up on a row the viewer may not edit by the
same rule (`website/src/api/editRule.ts`, fed by the mode route's `viewer_ids` and
`edit_rule`; until that read answers every row stays offered). One table,
`test/fixtures/shared_crew_edit_rule.json`, drives both sides' tests.

Sender in the prompt. The agent is told who sent a message with one line before
its text, `[from: <display name> (<login>)]` (`attribution.sender_line`, added in
`prompt_assembly._turn_build_prompt`). It is added when the turn's user row is by a
person other than this machine's owner (the local operator's subjects and the
owner's tailnet login), when more than one person has written in the session, or
when others can write in this Crew (`memory_changes.crew_is_shared`, the answer
`TURN_NOTE` uses), in which case the owner's rows read
`[from: owner (<owner login>)]`, so an unnamed message never passes for the
owner's. It reads the
server-stamped author already on the row; a merged queue row whose entries name
different people names no one and gets no line. Brackets, parentheses and control
characters are stripped from the label. On a Crew others can write in
(`crew_is_shared`), on a turn that carries a sender line, or in a session where a
person other than the owner wrote (`attribution.others_wrote`, read off the stored
authors, so it holds after a restart; a steer the person took back is not counted), a line of the tag's shape in text a person wrote (`[from:`
where a line opens, after markdown marks, in any case, spacing or compatibility
form) is rewritten to `[marker-removed]` (`markers.neutralize_sender_tag`): by
`turn.user_turn` when `build_message` is passed `sender_tags=True`, over everything
from the start of the user's range, or of the typed message when it starts earlier
(`sender_tags_from`: an API request's earlier messages ahead of its last user
message), to the end of the turn (so a quick prompt's
argument and an `@prompt` turn's `Additional context from user:` text are covered),
or the whole turn when there is no range or a hook rewrote it; and in the text put
before the typed text (a cancelled turn's request, queued notices) before the line
is added, so only the line Crew stamps reads as a tag. `[from:` mid-line is left as
written. A retry of a person's request (`_queue_recovery`, a requeue before any
output) keeps the stamped line out of the requeued text and carries it on the queue
entry; the retry stamps it again before the text, so it reads one intact line. An
edit that changes the queued retry's text drops the carried line
(`slot_queue_repository.queue_edit_by_id`): the new words are the editor's. The
same rewrite covers every other block the prompt puts before the request that can
hold a person's words: queued context (notes, merge cards), the interrupted request
a Resume restores, prompt hook output, the cold-start history replay and a linked
Slack thread's opening post (`turn._sender_tags`, `build_message`'s `sender_tags`). A Crew one person uses, in a session nobody else wrote in, gets no rewrite: its typed text and the text put
before it reach the prompt as written. Only the prompt carries the line and the
rewrite: the stored row, the transcript the UI shows, the channel mirror and the
system prompt are unchanged.

Trigger attribution. A session a schedule, a webhook or the Crew started names
that trigger instead of a person (`trigger.trigger_of`): `created_by` of
`cron:<job id>` (stamped only for a transport-attested cron caller), a key in the
`cron` or `hook` namespace in either separator spelling, or slot origin `system`.
The public attribution then carries `trigger` `{kind: scheduled | webhook |
system, ref, name}`, and never for a human creator. The UI reads
`Scheduled: <job name>`, `Webhook: <name>` or `Crew automation`. The job name
comes from the cron service's in-memory snapshot (`wiring.cron_job_namer`), so a
label costs no I/O; without it the label omits the name. A trigger is a label derived from editable records and grants
nothing.

External attribution output is suspended pending product reconciliation: no
tool call, outbound post or other downstream system receives "Requested by
<person>" text. The human stays in Crew records; a downstream system sees only
the Crew. `test_no_external_requested_by_attribution_is_emitted` pins it.

### Session list query

`session_query.query_sessions` runs over the whole persisted catalog, which the
route reads from the listing index (`routes_identity._catalog_rows`, through
`ConversationLog.list_sessions_indexed`): machine
transcripts are dropped, then the search (`q`, case-insensitive over title and
key) and the creator filter, then the page is cut. Order is newest `modified`
first with a key digest as the tiebreak. The cursor is a keyset position, so one
walk never returns a row twice; a session modified during a walk moves to the top
and appears on the next walk. It runs in a worker thread, as do the People body
and the mode route's creator scan: each parses every row's attribution, which on
the event loop would stall the gateway on a large catalog. `total_matching`
counts every session passing the search and the filter. `hidden_by_filter`
counts the sessions passing the search that the creator filter excluded. The
list covers persisted sessions; a slot that has never been saved is not in it.
The route answers only the dashboard user, and refuses an app token or an
internal caller with 403, so it reaches no session the existing list does not.
People and mode, which every open dashboard polls, read the same catalog with
the preview on: concurrent reads of the same route by one viewer share one build
that started after each of them arrived (`crew_board_flight`). The access check
runs per request; the key is the gateway and the viewer (for mode, also whether
the Crew is a relay team Crew), so two viewers never share an answer, and
nothing is kept between builds.

The `unattributed` filter (the older `unknown` value is accepted and echoed as
`unattributed`) lists sessions with no human creator and no named trigger; a
persisted legacy session has the owner as creator, so it is never listed there
(a channel-origin legacy session is). A
triggered session lists under All with its trigger. `mine` widens through every
principal id naming the viewer. An explicit creator id normally matches only
that id; when it names any local owner principal folded into the People row, it
matches every local owner principal id represented by that row. Filters change
visibility only; every session stays reachable with All.

The dashboard sidebar does not call this route. Its creator filter is the
**Started by** section of the session list's Sort & filter menu, one more
client-side filter dimension beside tags and models (`chat-sidebar/creators.ts`,
the `creators` dimension of `chat-sidebar/rows.ts`): it narrows the rows the
list already holds, live and peer rows alike, from each row's own
`attribution`, so closed sessions are reached through Older Sessions as before.
The section lists You (the verified viewer), each person in People (named
through `principalName`, so the owner reads `owner.owner_name`, and the owner's
row tagged "(Crew owner)" as People tags it, since the owner's sign-in can also
reach the Crew as a teammate under the same name), anyone a row
names that People does not, and Unattributed, each with its session count over
every row; a long name or e-mail is cut with an ellipsis and shown in full on
hover. Rows are checkboxes and ticked rows OR together. A row reads as the
byline does: the viewer's creator id is You, a human creator is that person, a
creator nobody can name with no trigger is Unattributed, a triggered session is
no one's, and a row with no attribution (a peer row) is hidden while the filter
narrows. You matches every id in the mode route's `viewer_ids`, so the
owner's sessions under another local id are theirs too; the row's byline, the
decision lines and the raised-by label read You by the same list
(`viewerIdsFor`, `useViewerIds`). While any row is ticked, a chip under the search box
names the selection ("Started by You or Bob") and its line says how many
sessions it keeps and how many it leaves out, counted over the rows every other
filter keeps ("3 matching · 3 hidden by this filter"); its × clears the
selection. The selection is remembered per Crew in local storage keyed by the
mode route's `crew_id` (`kc.shared-crew.creator-filter.<crew id>`, a JSON array;
the one key the older single-choice filter stored reads as a one-key
selection); a stored person no longer listed is ignored rather than allowed to
blank the list. A personal Crew, one that cannot attribute, one with the preview
off or one nobody else has joined hides the section, the chip and the bylines
(`useSharedCrewListView`, `SharedCrewBylineContext`; see People and setup modes).

The chat page reads a row the same way when it falls back to the first chat on
its own (`pages/chat/sharedCrewLanding.ts`, through the filter's own key,
`slotCreatorKey` in `api/sharedCrewMode.ts`): with the mode `network`, attribution
usable and an identified viewer, whatever the preview says, it skips every row
another person started and opens the first other row, or creates a chat when
none is left. Only that fallback waits for the capabilities and mode reads,
bounded by `FEATURE_PREVIEW_LOCK_WAIT_MS`; a chat the person picked, a link, the
stored, hinted or recent chat, the landing after a close and a personal Crew pick
as before.

### Audit

`ActionRecord` audits a consequential shared action: session create, message,
approval, question answer, steer, cancel, retry, control actions and memory changes. It names the
initiator, the responder where one exists, the runtime reference, the outcome and a
causal link. It carries ids, never prompt text or credentials.

`audit.record_action` writes it to the existing tamper-evident security event log
(`kiro_crew.sel`) as one `shared_crew_action` event: `caller_identity` is the
initiator's principal id, `operation` is `shared_crew.<action_type>`, `resources`
is the target, `request_id` the correlation id, and `metadata` holds the action
ids and a reduced principal (id, kind, provenance, login). That log's HMAC chain,
size rotation and age retention bound it; there is no second audit store.

Every record also carries, in `ActionRecord.extra` and the event metadata,
`workload_identity_ref`, always `unavailable` in this build, so the human and the
Crew workload are named separately. Work no person started (a
system or Unknown initiator in a `cron` or `hook` session) adds `trigger` `{kind,
ref, name}`; a human initiator never gets one. The causal join is the record's
`target` (the work id for work actions), `session_key`, `turn_id`,
`causal_action_id` and initiator id, and the initiator stays distinct from the
work's owner (`budget_key`) when a collaborator acts on someone else's work.

The write is the log's fail-closed `critical` mode, off the event loop, bounded by
`AUDIT_TIMEOUT_SECONDS`. `record_action` returns whether the record is confirmed.
When it is not, the action still applies and its response says it was not
audited (`audited: false`). A refused audit must not wedge a turn, and it must not
be reported as recorded. An action whose own durable row already names its actor
(a message row carries its author) is audited with `schedule_action_audit`,
which does not make the caller wait and makes no audit claim in the response; a
failed write is logged.

Audited sites, all through `schedule_action_audit`:

| Action | Site | Initiator | Responder | Outcome |
|---|---|---|---|---|
| `session_create` | `chat_api.slot_create` | request actor | | `accepted` |
| `message` | `chat_api.chat_send` | request actor | | `accepted` |
| `cancel` | `routes_admission.api_work_cancel`, target the work id | request actor | | `applied`, or `conflict` on a stale or illegal revision |
| `approval`, `question_answer` | `DecisionRegistry.resolve` (`decisions.audit_decision_response`), target the decision id | the decision's initiator | the verified responder | `applied` for the winner, `conflict` for a different response that lost, including one that reaches the settled decision after its wait ended (`DecisionRegistry.classify_late`, from the question answer and approval routes); a replay of the winner and a response to nothing pending add no record |
| `memory_change` | `cron.api_lessons_create` (`memory_changes.announce_replacement`), target `lesson:<category>` | the lesson's writer | | `applied`; only for a write that replaced stored lessons |
| `person_display` | `routes_people.api_set_display`, target `person:<user_id>` | the person who made the change | | `applied`; `display_change` in `extra` and the event metadata: `{user_id, login, old_name, new_name, avatar_changed}` |
| `start_now` | `routes_admission.api_slot_start_now` (`admission_start_now.record_attempt`), target the work id (empty for a caller refused before the slot is read) | request actor | | `applied` when the turn started (`forced` false when it was already admitted), `failed` when its admission write failed, `rejected` otherwise; `extra` `{over, in_use, max, code, forced, caller}` (`in_use` left out when no admission service is installed), plus `memory` on a `memory_floor` refusal and `queue` on an expired turn |

### Memory changes

Crew memory is fully shared. A lesson, correction or preference any admitted
person teaches (the `learn_add` tool, the dashboard, the CLI) is written to the
Crew's one store and applies to everyone, the owner included. The owner gets no
priority. `memory_changes` (`shared_crew/memory_changes.py`) owns the three things
around that write.

Writer. `writer_principal` derives who the write is attributed to, never from the
request body: the verified actor of a person's own dashboard request; for an agent
write (`learn_add` posts through the internal caller), whoever started the turn
running in the calling session (`decisions.running_turn_initiator`); else Unknown. A
known writer is stored on the row as `written_by` `{id, kind, name}` in both lesson
stores. A row without one (every lesson written before this) loads unchanged. A lesson
the chat approval card's Remember this saves (memory-skills-hooks, write source 5) is the
clicking person's own dashboard request, so its writer is whoever rejected the call: a
teammate's tick is the teammate's lesson, and the owner's name goes on one only when the
owner rejected.

Newest wins. The lesson stores decide what conflicts. The vector store (V1) replaces
an older lesson on topic overlap (shared keywords at least half the larger set) or
cosine similarity above 0.85, whoever wrote either, since every route write is
`user_explicit`. The JSONL store replaces a stored `preference` that overlaps a new
explicit `preference` the same way. A write with no NOT-clause that would replace a
lesson with one on keyword overlap is declined instead (`stored_clause_kept`; the rows
and tiers it covers are in `memory-skills-hooks.md`). A member's private V2 store
deletes only on an exact key. Two contradicting rules are never both kept, and the
route reports what it replaced in `superseded`.

Everyone is told. When `superseded` is not empty, `announce_replacement`:

1. Schedules one `memory_change` audit record: initiator the writer, target
   `lesson:<category>`, and in `extra` / the event metadata `memory_change`
   `{category, old: [summary], new: summary}`. Summaries are redacted
   (`_redact_memory_field`) and clipped to one line of `SUMMARY_MAX` (120)
   characters, at most `OLD_MAX` (5) old ones. No full lesson body, prompt text or
   secret.
2. In a shared Crew only (`crew_is_shared`: the writer came over a network path, a
   sharing path is on, the Crew is a team Crew on the Kiro relay, or the relay is on
   and not bound yet with start lease settings that could bind as a team (a team key or
   a workload identity, not the Crew's own Kiro sign-in; `RelayIngress.team_capable`,
   read by `kiro_relay.caller.relay_team_may_reach`),
   or anyone but the operator has been seen), appends a system
   notice to the session the write came from and sends a `shared_crew.memory_change`
   frame `{type, schema_version, change}` to the owner and every collaborator
   (`broadcast_to_collaborators`). The notice is an assistant row with
   `meta.kind = "memory_change"` (a `SYSTEM_NOTICE_KINDS` member on both sides) and
   `meta.memory_change` = the change payload `{actor: {id, kind, name}, session_key,
   category, new, old}`. Its text is English ("Bob changed a Crew preference: ...");
   the dashboard renders the localized `sharedCrew.memory_change_*` line from the
   payload.

A personal Crew has one person: the newer lesson still replaces the older one and
the audit record is still written, but no "changed by" notice or frame is sent. A
notice or audit failure never fails the write.

### Who is typing

One store means a stored fact about a person (`user.name`, `user.email`,
`user.role`) may be about someone other than the person typing. `speaker`
(`shared_crew/speaker.py`) says so in two prompts, on a Shared Crew only.

Shared. Both prompts ask `memory_changes.crew_is_shared`, the answer memory notices
use: a sharing path is on, the Crew is a team Crew on the Kiro relay or the relay is
on and not bound yet with a team-capable lease config, or a person has come in over a
network path since the gateway started. No writer is passed, because
a stored author is the public label and carries no provenance. Unreadable state
answers false. Consolidation asks its span first (below),
because the gateway forgets who came in when it restarts and a span is consolidated
later than it was written.

The turn. A dashboard turn's speaker is named by the `[from: ...]` line put before
its message (`attribution.sender_line`), when the stamped author is a person other
than the owner, for any writer once more than one person has written in the
session, and for the owner on a Shared Crew. On a Shared Crew, a dashboard turn a person typed
(`dashboard/chat_turn/prompt_assembly.py`) also hands `build_message`
`shared_crew=True`, so the message carries `TURN_NOTE` before the request: a stored
fact about a person may be about someone else, apply it to the person typing only
when it names them, and ask when it matters and cannot be told. A turn the owner
types alone in a session carries the note and no name. A turn no person sent carries
no note: a synthetic wake, a turn the dispatch does not mark as the person's own (a
monitor or autonudge wake), and any turn with a turn actor (`app`, `cron`, `crew`,
`subagent`, the gateway's own), whose latest stamped row can be the person who armed
the job.

Consolidation. `extraction_block` adds one block to the history consolidation prompt,
just before the conversation, when the span holds a turn a person typed
(`memory_origin_gate.classify_turn` is `human`; a steer the person took back is not) with an author. `writers` reads only
those turns, so a cron prompt or a subagent result names nobody, and tells people apart
by principal id, with the owner one writer under every id they write with. A span in which anyone but the owner typed a turn
(`owner.is_owner_principal`, which folds every id the owner writes under) gets the
block whatever `crew_is_shared` says now; a span the owner alone typed gets it only
when `crew_is_shared` is true. The block says "every turn a person typed was written by" one name
only when one person wrote all of them and each carries an author. Otherwise (several
writers, or a typed turn with no author) it lists the known writers, says the rows do
not say who wrote each, and asks for a fact about a person only when the text itself
says whose it is. Either way it asks for the person to be named in every fact about a
person, and for such a fact to be left out when its person cannot be told. Crew's own
pass (`history_consolidation_pass.py`) also gets the key rule: the person goes in the
key of a `user.*` fact (`user.<person>.<fact>`, lowercase with underscores), and a `user.*` fact about someone
else or about nobody is not updated or deleted. The pass that feeds a memory provider
(`memory_provider/consolidation.py`) has no keys and gets the block without that rule.

A personal Crew gets neither: its turn message and its consolidation prompt are
unchanged.

Channels are not covered. A reply typed in a channel thread that is linked to a
dashboard session runs as that session's dashboard turn and carries the note. A
channel's own turn (Slack, Telegram, WeCom) carries
`[CURRENT USER]` and no `TURN_NOTE`, and a channel row carries no stamped author, so
`writers` finds nobody in a channel-only span and the block is empty: several people in
one channel can still end up sharing one `user.name` with no person on it. That side
needs channel senders to be attributed first.

## 4. Admission and accepted work

### Operation state machine

`admission.TRANSITIONS` is the one state machine every entry point reports through.

```
submitted -> queued | admitted | rejected
queued -> admitted | cancelled | expired | reconciling
admitted -> running | queued | cancelled | expired | reconciling | failed
running -> cancelling | completed | failed | reconciling
cancelling -> cancelled | completed | failed | reconciling
reconciling -> queued | running | completed | failed | cancelled | unknown_outcome
```

`submitted` exists only in the client. `rejected` is reachable only from it, and
`AcceptedWork` refuses both: a rejected request was never accepted. `admitted ->
queued` is a start-time revalidation that found capacity gone; `admitted ->
cancelled` is one that found the grant or policy revoked, so a queue record is never
standing permission. `reconciling -> queued` requires proof the work never started.
Ambiguous execution after a crash ends in `unknown_outcome` and is surfaced, never
replayed.

`TASKQ_STATE_MAP` maps every `kiro_crew.taskq.model` state onto this machine; the
durable queue stays the store of record and this is its projection.

### Capacity accounting

Work counts against active capacity in `CAPACITY_HOLDING` and against queue depth
while `queued`. `AdmissionService._maybe_release` returns capacity only for terminal
work whose runtime is proven stopped and whose children have all settled.
Restart, disconnect or lease expiry therefore never frees a slot while a child lives.

`RuntimeOwnershipRef` points into the existing ownership registry
(`runtime_ownership` lease, `RuntimeTenancy` epoch, taskq generation, systemd scope
unit). It is not a second registry. Its `liveness` is what the reconciler proved,
never what a client reported.

### Requests and idempotency

`AdmissionRequest.budget_key` is the initiator's principal id (`identity.budget_id`:
the owner's one id for every local token subject of theirs). It is never the session
creator and never a per-device token, so tabs, devices, reconnects and child tasks of
one person share one budget. Work in a shared session is charged to whoever started
it.

The client sends an `Idempotency-Key` header per logical send and reuses it on retry.
The deduplication scope is `idempotency_scope(budget_key, session_key, key)`, retained
for `IDEMPOTENCY_TTL_SECONDS`. A replay with the same `request_digest` returns the
existing `AcceptedWork`; a different digest is `idempotency_conflict`. A retry never
runs a prompt twice.

A chat send asks `admission_entry.chat_replay` before it writes anything, so a retry
under a key already accepted, whether the first send started a turn, queued behind a
busy session or already finished, answers JSON with `replayed: true`, the recorded
`admission` and, for a queued message, its `queue_id`. It appends no row, queues
nothing, starts no turn and opens no stream. Only a client-supplied key can match;
every chat path records the same digest (`admission_entry.chat_digest`), so a retry
matches whichever path the first send took. A replayed `Admission` handle closes its
coroutine unrun.

### Responses

A lost send race is settled before admission and is not an admission refusal:
it answers 409 `send_race` with the winner (section 5, First submit wins), or 409
`send_pending` with no winner when another send was still pending past the settle
wait, and creates no `AcceptedWork`. The race-versus-queue boundary is open; the POC
settles races by revision compare-and-set and leaves capacity to admission.

A refusal or conflict answers `admission.error_body`: the dashboard's
`{"error", "code"}` envelope, plus `capacity` on a limit and `current` (the public
`AcceptedWork`) on a conflict, so a stale UI action reconciles against server truth.
The status comes from `REASON_HTTP_STATUS`, and a refusal with a retry hint sends
`Retry-After` (`retry_after_header`). `CapacityResponse` reports both scopes' limits
and usage and the effective `EnforcementLevel`. It has no wait-time field, because the
scheduler cannot back one.

### Fairness

Owner: `shared_crew.scheduler` (pure; one lock, so a race at the limit admits exactly
as many as there are slots) behind `shared_crew.admission_gate.AdmissionService`.

Two work classes. A ROOT (chat turn, task run, workflow run, cron run) is admitted
while its principal holds fewer than `principal_active` and the Crew fewer than
`crew_active` root slots; otherwise it waits in its principal's FIFO, bounded by
`principal_queue` and `crew_queue`, and a submission past either is refused
`principal_queue_full` / `crew_queue_full`. A CHILD (subagent) never queues here:
the durable task queue is its queue, so the gate bounds what a principal and the
Crew have outstanding (`principal_children`, `crew_children`) and refuses past it.
Background runs (task runner, workflows) cannot wait in a request, so they start
now or are refused with the active-limit reason.

A message sent to a session whose turn is running (or held behind its running
subagents) waits for that turn, not for capacity. It is accepted as parked work
(`admit(park=True)`, `FairScheduler.park`): durably `queued`, charged to its sender,
bounded by `principal_queue` and `crew_queue` and `max_request_bytes` like any root,
and counted in `queued` capacity, but never dispatched. The queue entry carries its
work id (`admission_entry.QUEUED_WORK_META_KEY`); the session's drain runs the turn
as that work (`turn_gate.queued_work`, `AdmissionService.start_parked`), which takes
its place in the fair queue then. Messages a drain merges into one turn end with that
turn's outcome (`extra.merged_into`).

Parked message states. Who owns a parked message's work decides who may end it;
`sweep_parked` follows this table on every tick, re-reading `is_parked` before it acts
on each ticket because its snapshot goes stale across an `_end`:

| State | Tell | Owner | The sweep |
|---|---|---|---|
| Being sent | parked, `Ticket.stamped` false | the send (`admit`, then the route that stamps or refuses) | waits one `queue_expiry` from the reservation (`Ticket.enqueued_at`), then treats it as a send that never finished |
| In the queue | stamped, the probe finds the card | the card, that is, the person | never ends it; renews an expiry that passed |
| Left the queue | stamped, card gone, not handed off | nobody | ends it `cancelled` (`queue_entry_gone`) at once |
| Handed off | `Ticket.handed_off` (`turn_gate.queued_work` → `note_handed_off`) | the turn starting it | ends it once the expiry the hand-off renewed passes |
| No longer parked | started, merged as a follower | scheduler, turn, primary | never touches it |

`stamp_queued_work` sets `Ticket.stamped` (`note_stamped`); the bounded queue-id cache
is not read for it. With no probe, a parked message expires on `expires_at`. A
person's cancel, admission turned off and restart reconcile may also end any of these.
Leaving the queue frees its place at once, so repeated cancels cannot fill
`principal_queue`. A card cancelled through the work API, or whose sender was removed,
does not run.

The startup drain (`drain_restored_parked_sends`) starts the parked cards that the saved
queue holds, and the periodic save of a chat runs every 5 seconds, so a crash before it can
bring back a removed card. The card's Cancel, a hard stop, a rewind that discards it and the
drain's dropped-authorization sweep therefore save the chat at once
(`dashboard/queue_removal.save_removal`, which moves `flush_slot_now` forward in a thread).

- Only a removed card that names parked work asks for this save. No restart starts any
  other card by itself, so it is left to the periodic save.
- Removals made before a save reads the queue share it, and two of these saves of one chat
  start at least 1 second apart. Each starts after the save that accepting a message began
  (`start_queue_persist`), which can still hold the removed card. A refused save is tried again for up to 3 seconds; after
  that it is owed to the periodic save.
- The first three wait up to 3 seconds for the save before they answer; it goes on after
  that. The sweep takes the card off at once and announces the drop (`queue_pop`, the
  notices, the audit row) when the save is known or those 3 seconds pass; with no save to
  wait for it announces the drop at once.
- A removal never fails because the chat cannot be saved. Cancel, hard stop and rewind
  answer `ok` with a `warning` and the code `queue_cancel_not_durable` (a hard stop that
  also could not clear webhook messages keeps `webhook_messages_not_cleared`, and its
  `warning` says both), and all four add a notice row to the chat. Until the save lands a
  crash can still start the message.

Capacity lives in memory (the scheduler and the live table); the store is the
durable record. When any admission write fails (promotion, the pre-start
`running` write, settle, cancel, expiry, attach; the task store is locked past its
timeout), `AdmissionService._fail_closed` ends the work in memory at once: it
stops the child (`_stop_child`), wakes every waiter and logs a warning. The work
keeps its slot and stays tracked with its last durable record
(`_Live.unpersisted`); every ticker pass retries the terminal write
(`admission_settle.persist_pending`) and frees the slot only once the store
records it, so capacity is never released ahead of the durable transition. The
in-memory end is the one the retry writes: when the durable state cannot reach
`failed` (a `queued` record), memory and store both say `cancelled`. A
merged queued message whose settlement write fails is kept the same way. A
deadline whose `cancelling` write fails still stops the
child. A caller cancelled before its work starts (a queued chat closed while it
waits) ends that work `cancelled` (`admission_parked.end_unstarted`); any other
error before the start fails it closed, so its ticket holds a slot only until
its terminal write lands.

A background run admitted now can be cancelled while its start is still in flight.
`_end` remembers the ended, not-yet-attached work with its operation's cancel hook,
and `attach_child` then finds no live record and stops the new execution through
that hook, so cancelled work never keeps running outside admission.

A task run is registered and persisted by the task runner before `attach_child`,
and the task runner resumes a run it finds running after a gateway stop. So the
task runner's entry points (`/api/taskrunner` start, retry and execute) first write
the run id as `extra.execution_id` on the still-`admitted` record
(`admission_run_link.link_run`); start chooses that id itself (`mint_task_id`) and
hands it to `start_background(task_id=...)`. If the record cannot take the id, the
run is refused and nothing starts. The gateway installs the task runner's probe
before reconciliation (`HostHooks.run_probes`), so a restart holds such a record
until the probe settles it. The probe answers a `planned` or `paused` run with no
live start as `cancelled` (it holds no runtime). A start in flight
(`_start_ids_in_flight`), a live run task, and a run the restart recovered as
`paused` or `planned` whose resume the task queue's adoption sweep has not decided yet
(`TaskRunner._recovery_pending`) all answer "still running". The wait ends
(`end_recovery_wait`) when the sweep finishes or fails, when the queue is
detached, and at boot past the store-ready pass when no sweep was armed.

A child spawn's subagent row becomes dispatchable inside the spawn call, before
`attach_child`. So every child spawn path (`/api/spawn`, `/api/spawn/{id}/continue`,
the retry, an app's background spawn) first mints the run id, writes it as
`extra.execution_id` on the still-`admitted` record and binds the run key
`subagent:<id>` to the admitted budget (`admission_link.link_spawn`, which writes the
id through `admission_run_link.link`); the spawn then
runs under that id (`_preassigned_id`). A start the subagent queue releases later (a
queue drain, an approval, a parentless spawn) reads that binding, so it lands in the
admitted person's slice. If the record cannot take the id, the spawn is refused and
nothing starts.

Across principals the scheduler is deficit round robin. Principals with queued roots
sit in a ring; a visit adds the quantum (1) to the principal's deficit and admits
while the deficit covers the head ticket's weight (1) and both scopes have room. A
principal blocked by its own limit is skipped with its deficit reset, so no credit
is banked while ineligible. Within one principal the queue is FIFO, so order within
a session is kept. The subagent pump's existing lane round-robin becomes per person
too: `taskq.lanes.set_lane_resolver` maps a root session to `principal:<id>` while
admission is on.

Starvation bound: with `P` principals holding eligible queued work, a continuously
eligible principal is admitted within `(P - 1) * (quantum + max_weight - 1)`
admissions of others, which is `P - 1` with the defaults. Every admitted root ends
within its run deadline, so the wall-clock wait is at most
`ceil(P / crew_active)` root deadlines. A message a person sent from an open chat waits
for capacity as long as that chat is open. Which work that is gets decided once, at
admission, and kept only in memory: the chat send route marks a person's own send
(`admission_entry.PERSON_SEND_KEY`, never set for an app, a script cron or an agent),
and the drain marks a turn admitted afresh for queue entries that people wrote
(`turn_gate._queued_people`). That work's `Ticket.wait_while` reads `slot_is_live` for
its chat, and the three places that end queued work for its age skip it while that
holds (`Ticket.waits`, read by `FairScheduler.expire` and `_promote`). So it starts
when capacity frees, or ends on the next tick once its chat closes, or when a Stop
cancels it, and it keeps its place in line. Other queued work (a channel reply, an
app, cron or agent-started turn, a turn whose chat closed) that would wait past
`queue_expiry` expires `queue_expired`, reported, never hidden. A restart still ends
queued chat turns: the mark is not stored. While a chat turn waits
the slot reports `admission_queued`: the queued message shows what it waits on with the
live running count, and the chat shows no working indicator, run clock or sidebar
"Thinking" for it. The slot's `running` stays true (the turn is in flight), so every
dashboard place that shows a session or Bot as running reads `sessionLane.turnRunning`
(or `hasRunningWork` / `onlyWaitsForAdmission`, built on it), never `running` alone:
the sidebar row and its Bot word, the compact live dot, the crew header, the Workers
panel's lead row, `openedSessionRunning` and the Bot avatar. Places that mean "in
flight" keep `running`: the close warning, the In progress filter, the active sort, the
stale fold and the board's Working lane.

Who is charged. The initiator, read from `request[ACTOR_REQUEST_KEY]`
(`admission_gate.actor_budget`); never the session creator. The owner's local token
subjects (`local-app`, `local-startup`, the configured owner id), at the machine or
over the relay, are charged to the owner subject's id (`identity.budget_id`), so the
owner's tabs share one budget; their principal ids and provenances are unchanged.
A drained queued message is charged to its author's `budget_id` too
(`turn_gate.queued_initiator`), so it runs as the work it was parked as.
Every caller without a principal is `p_unknown`, one shared bucket. A child inherits
the budget and root of the work running in its parent session
(`budget_for_session`), so a collaborator steering or spawning inside someone else's
turn charges that turn's initiator. Cron
and loopback automation with no recorded initiator charge `Principal.system("automation")`,
which has the same limits as anyone. A cron run a person starts by hand (the dashboard's
Run now, which calls `POST /api/crons/{job_id}/run`, or the Crew API's
`POST /v1/crew/schedules/{schedule_id}/run`) is charged to that person's
budget (`admission_entry.run_initiator`), which the run's claim keeps
(`_RunClaim.initiator`, read by `admission_entry.cron_run_budget`); a run an agent
starts with `cron_trigger` is internal work, charged as below, and a run started with an
app's own credential has no initiator, so it is charged as the app's `CronSDK` run is.
A cron message run that fair admission holds asks the fire-time governance gate again
once it has its slot, in admission's pre-start revalidation (`admit_and_run`'s
`revalidate`, given `admitted_cron_dispatch`'s `still_allowed`), so a policy turned off
while it waited refuses it as a fire-time denial, as the Crew API schedule run's check
after its wait does, and ends its work `cancelled` (`policy_changed`).
Work an agent starts from inside a turn reaches
the gateway on the internal transport naming its calling session (`X-Session-Key`,
set by the in-process MCP broker). The header alone is the caller's word, so the
session counts only once proven (`admission_gate.attest_internal_session`): the
auth layer kernel-attested the declared key (`peer_verified`), or a per-session token
the gateway signed (`X-Session-Token`, `session_token_sig`) names it. The work is
charged to the principal admission bound to that session server-side
(`internal_initiator`, `budget_for_session`). An internal request whose session is
unproven or holds no work is charged to the bounded Unknown bucket, never to
automation, so a person cannot gain a second budget through automation.

Native Slack's capacity entry uses its dispatcher's `_is_control_message`
predicate, so bang commands such as `!yolo off` and modifier-only messages reach
their existing sender and channel-policy checks without waiting for model
capacity. An OPTIONS answer (`interpret_commands=False`) is never a control there
and waits for capacity. Mention and privacy-token parsing are shared with dispatch; a privacy
modifier with a remaining prompt still faces admission. Model messages re-enter
the full handler after admission, preserving its start-time checks. Telegram and
`ChannelTurns` callers dispatch commands before entering their turn gates.

A turn started from another turn's end (the chat queue drain, a Side Chat follow-up, a channel wake or held retry) starts outside its predecessor's admission (`turn_gate.independent_turn`) and is admitted on its own; work nested inside a turn stays in that turn's admission.

### Start now

Owner: `shared_crew.admission_start_now` ([RFC, #55507](https://github.com/kirodotdev/KiroCrew/pull/55507)). The machine owner can start one chat turn that fair admission holds queued, above the limit that holds it.
`POST /api/chat/slots/{slot}/start-now` takes the body's `work_id` when it has the `new_work_id` shape and is the tab's waiting turn (which `admitted_chat_turn` sets with the pending mark) or its admitted turn until it settles, each matched on its own (`admission_entry.startable_work_id`), so a retry finds a running turn past a parked follow-up. Any other id (a parked follow-up, a finished turn) answers `not_queued` and forces nothing, and only an id of that shape reaches the audit target; otherwise it calls `start_now`:

1. A work id that already holds a slot answers `started` with `forced: false` once its `admitted` write has landed (an in-flight one is awaited); a parked message (waiting behind its own session's running turn), a child and an unknown id answer `not_queued`, and a turn whose end is still being written waits up to 5 s for it (`END_SETTLE_SECS`), so a failed write answers `runtime_error` and one still unwritten answers `not_queued` with `queue: end_unsettled` in the audit.
2. While `START_NOW_EXTRA_MAX` (2, a constant in `shared_crew/scheduler.py` that `force_admit` reads) forced turns hold a slot, it answers `start_now_limit`. A start whose caller is `app` also answers it while `START_NOW_APP_EXTRA_MAX` (1) app-forced turns hold a slot, all apps together, so apps never take both and leave the owner none.
3. The memory floor is read off the loop (`spawn_min_memory_gb` against `_host_memory_reading_off_loop`). On a turn still queued after the read, one past its queue expiry whose sender no longer waits ends `expired` (`queue_expired`) and answers `not_queued` (`runtime_error` if that write fails); then a reading below the floor, or none (unreadable cgroup usage included), answers `memory_floor`. A turn admitted during the read is step 1.
4. `FairScheduler.force_admit` takes the ticket out of its person's FIFO as `cancel_queued` does, marks it `forced` and activates it with no limit check. The answer names the scopes it went past (`principal`, `crew`).
5. The record moves `queued -> admitted` with the root run deadline and `extra.forced` / `extra.forced_over` / `extra.forced_by` (the caller type), written by a promotion task the service owns, so a caller cancelled mid-write cannot leave the ticket active and the turn queued. The same task waits for the final outcome and hands it to the caller's recorder (`start_now(record=...)`), so a forced start writes one audit row and one count even when its caller stops waiting; the caller records only an outcome not already recorded. The turn's own waiter runs it as for any admission: the session start gate and the MCP spawn gate still apply. When that write fails the work ends (`_fail_closed`) and the answer is `runtime_error`, never `started`; an expiry or cancellation that ends it first answers `not_queued`.

A forced turn counts in `root_active` and the Crew total like any other, so the scope it pushed over admits nothing new until it is back under its limit (the charge-back). A forced turn that ends frees its share. On restart `_reconcile_one` copies `extra.forced`, and whether `extra.forced_by` is `app`, onto the held ticket (`Ticket.restore_forced`), so a forced turn still running keeps counting toward both caps. Every attempt is audited (`start_now`, §3 Audit), logged at `info` and counted on `kirocrew.shared_crew.start_now` once, with the authenticated caller type (`dashboard`, `app`, `internal`). A request refused before the handler is recorded by `routes_admission.record_checkpoint_refusal`, which the slot-ownership checkpoint, the app-scope check (which then answers `app_token_not_allowed`) and each internal-auth refusal call (an app backend there gets `app_token_not_allowed` too). Each row names the matched tab's session when no work record names one, and an actor not yet published is the verified app, else the `internal` caller. The handler records the rest, an unknown slot included. With admission off nothing is queued, so the route answers `not_queued`, also when a refresh turns it off during the memory read.

Apps reach Start now only through `ChatSlotSDK.start_now(state, slot)` (App SDK level 116, `apps/chat_slot_start_now.py`); the route keeps refusing an app token. The SDK applies `stop_turn`'s check (`_require_live`): a slot that is not the app's own live slot, the owner's chats and another app's included, answers the route's uniform `slot_not_found` body and forces nothing; its audit row's `code` is `slot_not_found`, as the route's unknown slot's is, while the metric keeps `not_queued`. On its own slot it takes the slot's waiting turn (`admission_entry.slot_work_id`), never a parked follow-up or the turn it waits behind, so those answer `not_queued`; it calls `start_now` with the caller `app`, records the attempt as the route does with the app's principal, and answers the route's JSON body (`admission_start_now.outcome_body`, which the route's 200 body also comes from). An app's slots run as the automation person, so the charge-back lands there. No Crew API scope reaches the owner's chats for this (RFC decision 6).

**Dashboard.** The slot row carries `admission_work_id`, the waiting turn's id (`admission_entry.pending_work_id`, `""` when none waits). `StartNowButton` (`website/src/pages/chat/shared-crew/`) sits on the sidebar row's queued line and on the waiting user message's line (`QueuedSendLabel`), and posts that slot id. `QueuedSendLabel` also selects Cancel, its revision and its reason by that id; without a matching queued chat-turn item it offers no Cancel. A parked follow-up is broadcast as a later `user` row carrying `meta.queuedEntryId` and its parked work id in `meta.sharedCrewWork` (`admission_entry.QUEUED_WORK_META_KEY`, copied from the queue entry by `responsive_chat.write_row_at_send`). The slot row also carries `admission_queue_ids`, the queue ids of the drained sends the waiting turn runs (`admission_entry.pending_queue_ids`, `[]` for a turn queued at send time): `turn_gate.queued_work` records the drained entries' ids and `gate_turn` hands them to `admitted_chat_turn`, which keeps them while the turn waits and drops them, unless a successor replaced them, once it starts or ends. Beside them it carries `admission_row_mid`, the `meta.mid` of the row the waiting turn runs on (`admission_entry.pending_row_mid`, `""` when none waits): `gate_turn` reads it off the drain's `_current_message`, and `admitted_chat_turn` keeps and drops it with the queue ids. `queuedAdmissionRow` puts the action on the `user` row with that `meta.mid` first. A merge whose last entry is a steer the previous turn never took (`steer_queue` requeues it) runs on the steer's own row, which was written when the steer was sent and so carries no `queuedEntryId`. Without that mid, or when no loaded row has it, `queuedAdmissionRow` puts the action on the newest `user` row whose `queuedEntryId` is one of those ids, the row `responsive_chat.reusable_row` anchors a merged turn on. That also holds when the drain re-admitted a merge under a new work id (`admit_turn`), which no row names. With no such row it takes the `user` row whose `sharedCrewWork` equals `admission_work_id`, which is a follow-up the drain's `start_parked` queued for admission unchanged; with neither it takes the newest `user` row without `queuedEntryId` that the gateway has echoed (no `meta.optimistic`) and that is not a Bot chat's parked-message bubble (`meta.queuedBubble`), so a follow-up still parked behind the waiting turn does not take the action from it. It reads no turn end, so a recovery's second `turn_stats` reply or an attachment drained alone before a merge cannot move the action. A gateway that sends no `admission_queue_ids` cannot tell a merged drain from a turn queued at send time, so unless a row's `sharedCrewWork` names the waiting turn the message line shows no Start now or Cancel; the sidebar row's button, which needs only `admission_work_id`, still shows. A gateway without `admission_work_id` gets no button. It renders only while `useOwnerOnlyAction('start_now.use')` lets the viewer through, so a teammate never sees it. On the sidebar row an `InfoTip` beside it, also named by the button's `aria-describedby`, says what it costs in detail (`sharedCrew.start_now_detail`, the sidebar's text from before the message line had one): it runs over the limit the turn waits on, the personal or the Crew limit, using one early start; other queued turns keep their place; and up to two can start early at once. On the message line `QueuedSendLabel` draws a short cost line as visible text instead (`sharedCrew.start_now_cost`: it runs the message now, ahead of the limit, and the other waiting messages keep their place; it names neither limit, since the row cannot tell which one holds the turn), which the button's `aria-describedby` names, so the button there has no `InfoTip`. When the capacity read carries `start_now` with `in_use >= max`, the button stays and that line, and its description, say instead what a press would answer: two messages already started early, try again when one ends, and until then a press is refused (`sharedCrew.start_now_limit`, the same text the refusal notice shows). That line and the reason are sized to the Queued / Cancel / Start now row and wrap balanced (`text-balance`), so they read as that send's controls. Once the waiting turn leaves the queue the line goes away. Both buttons, and Cancel, take their accessible name from their visible text; Cancel (`sharedCrew.cancel_work`) leaves the message in the transcript and cancels only its turn. A Bot's chat picks the row with the same `useQueuedLabel` as the Sessions chat; there the line's notices offer no agent hand-off, which would leave the page and drop a staged quote, and the line says a failed capabilities read itself (`ownsCapabilityRead`), since that pane mounts no `SessionCollabStrip`. A 200 leaves the next row push and the work read to clear the queued state; `start_now_limit` and `memory_floor` keep the button and show an `ErrorNotice` with the agent hand-off. The memory text says the host cannot confirm enough memory, which covers both a below-floor reading and an unavailable reading. Sidebar feedback is a popover (`components/ui/popover`) anchored at the button's left edge, outside the status line's clipping and fixed-height layout; Escape, a press outside it, its Dismiss control and any scroll close it, and Escape and Dismiss give focus back to the button. Its wrapper stops mouse-down and click propagation before the row's selection handler, including while the button is busy. On the message line the notice renders below the Queued / Cancel / Start now row (`feedbackSlot`), so the button keeps its place. `not_queued` only refreshes the work read. A Start now or Cancel request that throws shows `sharedCrew.start_now_failed` or `sharedCrew.cancel_failed`, translated when it renders rather than when it failed, and its agent hand-off carries the request's own report (`reportForError`): the endpoint, status and backend code. `GET /api/shared-crew/capacity` also says `crew_concurrency_set` (the Crew limit is below `NO_CREW_LIMIT`); a teammate's queued line adds "The Crew owner started a turn ahead of the queue." while that is true and `start_now.in_use > 0`, naming no chat or person.

### Accepted work, revalidation and recovery

`shared_crew.work_store` keeps each `AcceptedWork` as one `accepted_work` row in
`tasks.db` (`taskq.store_work`, created by `taskq.migrate`; additive, so the schema
version stays and an older build leaves the table in place). The row is committed
before the caller hears `admitted` or `queued`. Idempotency is the unique `scope`
column; a replay returns the stored record and a replayed handle never runs twice.
Terminal rows are purged after `IDEMPOTENCY_TTL_SECONDS`.

`Admission.run` waits for a slot, then revalidates right before starting: queue
expiry, `policy_version` (a change to `admission_enabled`, `hard_limits` or
`containment_enabled` since acceptance is `policy_changed`), the hard-limit probe,
and the entry point's own check (a chat slot must still be live, and no Stop was
recorded on its session since the wait began: `admitted_chat_turn`'s `stop_count`,
not read for an agent-started turn; either ends the turn `cancelled_by_user` with no
capacity note). `running` is
written before the work launches, so `admitted` proves it never started, unless it
names a run id: a child's, or one an operation's probe can find. A queued
chat turn holds the slot reservation; while it waits a later send on that slot
cannot steer into it (`admission_entry.admission_pending`) and queues instead, so a
queued prompt is never delivered as a steer. A dashboard Stop or Interrupt pressed
while a send waits there, before its runner starts, cancels the work
(`admission_entry.cancel_waiting_send`), and the turn ends unstarted through its own
hand-off. A person's channel message waiting in `turn_gate.run_channel_turn` is
cancelled the same way, at once, when its SENDER's channel Stop names its
conversation during the wait (`turn_gate.cancel_waiting_channel_turns`, awaited by
`messaging.commands.note_user_stop` and WhatsApp's `_handle_stop`): the session
manager records a Stop only for a key with a live session, and a chat's first message
has none yet. `run_admitted` registers such a wait (`admission_entry.hold_waiting_channel_turn`)
under its canonical session key with the sender's owner token once the submission was
not rejected, and drops it in the revalidation (before `running`) and on every way
out, so a Stop never cancels started work. The Stop cancels only entries carrying the
caller's token, the one their channel's queue clear uses: on a shared key (a unified
DM, a group) another person's waiting message still runs, and an empty token cancels
nothing. The work then ends `cancelled_by_user` through `AdmissionEnded`, leaves the
queue at once, and gets no capacity note. A monitor wake is left out: a refused wake
retries.

Disabling admission affects new submissions immediately. Maintenance keeps running
until accepted live work settles: queued work (including parked messages) ends
`cancelled` with `policy_changed`, waking its waiters without running its coroutine;
attached executions keep their reservations until their owner reports them terminal.
Messages merged into a running turn keep that turn's outcome.
The ticker stops once disabled admission has no live work left.

The gateway's own stop (a signal or an in-app restart, read through
`host_hooks.shutdown_probe`) never records `completed` for work it cut: a running
turn that returns once the stop began ends `cancelled` with
`extra.reconcile_detail = host_stopped_while_running`, and admitted or queued work
that would start then ends `cancelled` with `host_stopped_before_start`, unrun.

Deadlines: `root_deadline_seconds` for roots, `child_deadline_seconds` for children
and background runs, enforced by `AdmissionService.tick` (once a second): it cancels
the work and records `cancelled` with `run_deadline`. A root's slot is released only
after its own task ended and every child it started settled; a child's slot only
after its owner (subagent manager, task runner, workflow registry) reports it
terminal.

Both server entry points (the dashboard and the API-only server) register the same
startup lifecycle. Before the socket binds, `startup_check` runs only the bounded
containment probe and publishes the hard-mode refusal; reconciliation and the stale
slice sweep run as a maintenance task after the socket is ready, and the shutdown
cancels it. Before the first admission or capacity read of a process, `ensure_ready`
reconciles every non-terminal row. The gateway also awaits it before it opens the
durable subagent queue (`admission_link.release_after_reconcile`), so a recovered
child's run key is bound again before its dispatch can start. It opens only once
every surviving linked child is held and bound: a child whose reconcile raised
(`ensure_ready` logs it and still marks itself ready) is reconciled again first,
and under hard limits each such child's slice must be applied, as a live
admission requires. Until then the queue stays held and the check retries every
`DISPATCH_RETRY_SECONDS` (30 s); with admission off the queue opens at once:

| Found | Becomes | Capacity |
|---|---|---|
| `queued`, `admitted` (no linked run id) | `reconciling`, then `queued` and relaunched when a relauncher is registered for its operation and payload, else `cancelled` with `extra.reconcile_detail = host_restarted_before_start` | held only if requeued |
| `running`, `cancelling` with no unit of its own | `reconciling` -> `unknown_outcome` (`cancelled` if a cancel was asked) | released once proven stopped |
| `running` with a live scope unit, or a principal slice holding a populated `kirocrew-rt-*.scope` | `reconciling`; the scopes found are stopped (`extra.orphans_reaped`), and the row ends `unknown_outcome` once `systemctl is-active` says each stopped | held |
| child or probed background run, including a `queued` or `admitted` one that names its run id | `reconciling`; its owner reconciles the run and the probe settles the row; a child's run key `subagent:<id>` is bound to its budget again and its slice prepared, so a recovered dispatch lands in that person's slice | held |

Nothing that may have run is replayed. No relauncher is registered for chat turns in
this build, so a chat turn queued across a restart ends `cancelled`, and the session
says so in an error row (`host_hooks.reconcile_note`, also for `unknown_outcome`). A
parked message is the exception: its queue entry is saved with the session and drains
again after the restart. A session that has never been saved gets its metadata line
before its first work is accepted (`host_hooks.ensure_slot_recorded`), so a crash
right after the accept cannot leave a work record for a session that is gone.
A false persistence result refuses the chat send before admission; child cancellation
uses the manager's off-loop queued stop under its refill hold, and a finished
`user_stopped` child settles as `cancelled` rather than `completed`.

A chat turn's work carries its accepted prompt and author as its payload
(`admission_entry.CHAT_PROMPT_PAYLOAD_KEY`, `CHAT_AUTHOR_PAYLOAD_KEY`) until it ends;
reconciliation reads it before the terminal write clears it and hands it to the note.
When that read fails (`TaskStoreUnavailable`, or a stored value that is not JSON),
the work still ends, its note carries no prompt, and
`admission_settle.reconcile_payload` logs one WARNING naming the work id and the
error class; work with no stored payload logs nothing.
Notes wait until the startup restore has built its slots
(`host_hooks.mark_sessions_restored`). A session no slot holds is opened from disk,
so a session the crash left without an open-tab record can be opened; when it never
saved the accepted prompt, the prompt is put back as its user row ahead of the note.
That row keeps every mark the live row had, because the payload also carries the
row's meta (`CHAT_ROW_META_PAYLOAD_KEY`).
The prompt is only shown, never run again.

### Containment

Owner: `shared_crew.containment`, reusing `sandbox_cgroup` and `sandbox_slice`.
Each principal's runtimes start in `kirocrew-agents-<instance>-p<sha256(id)[:12]>.slice`,
a child of the instance slice, sized by `systemctl --user set-property --runtime`
(`principal_cpu_quota_percent`, `principal_memory_max_mb`, `principal_tasks_max`); the
instance slice gets `crew_cpu_quota_percent`. `sandbox_slice.cgroup_scope_argv` picks
the principal slice from the `principal_scope` context the gate sets around admitted
work and around subagent run tasks. A principal slice nothing of its principal has
used for `SLICE_IDLE_SECONDS` (600) is stopped and its runtime drop-ins removed
(`systemctl --user stop` then `revert`), only while no runtime scope in it holds a
process; the gateway's stop releases every one at once, including the slice of a turn the
stop interrupted, repeating the sweep a bounded number of times
(`SHUTDOWN_SWEEP_ROUNDS`) while a runtime scope it ended still empties, then the
instance slice once its own control group is empty (`release_instance_slice`). The
gateway's hard-exit path runs the same release after it reaps orphaned sessions, so a
graceful shutdown that ran out of time does not skip it. Its start releases those an
earlier process left (`AdmissionService.sweep_slices`, `shutdown_cleanup`,
`release_stale_slices`). The slice is forgotten before it is stopped, so a spawn
racing the release lands in the instance slice. A shared session's runtime is one process, so it
stays in the slice of the initiator whose turn started it; later turns by others are
bounded by admission counts, not that slice.

With the runtime fabric on, an engine several chats may join starts in the instance
slice instead, whoever opens it first (`providers.chat_share_fabric`, `principal_scope(None)`
around its launch): one person's `principal_memory_max_mb` must not end the turns of
everyone else on it. A process sits in one cgroup, so a person's slice then bounds only
the engines that serve their chats alone; the instance slice keeps every ceiling it has,
and admission still counts turns per person. The work record still names the person's
slice as `containment_unit`.

The guarantee is `best_effort` and is reported that way: the kernel enforces the
CPU, memory and pids ceilings for cooperative or buggy work, but every runtime runs as
the gateway's uid, which can reach the user bus and the delegated subtree, so
adversarial escape is not closed (`adversarial_escape_closed: false`). IO is not
delegated on the supported profile and is `unavailable`. Disk is `app_accounting`:
`shared_crew.accounting` sums the request bytes on a principal's kept `accepted_work`
rows and refuses past `principal_storage_bytes` with `storage_limit`; it is not a
filesystem quota. A row's bytes stop counting when the row is purged (a send over the
limit purges expired rows before it is refused) or when its session is deleted from
history (`slot_teardown._remove_slot_for_history_key`).

`hard_limits` turns any missing prerequisite (`not_linux`, `systemd_run_untrusted`,
`systemctl_untrusted`, `no_user_session`, `user_bus_unreachable`, `not_cgroup_v2`,
`controllers_not_delegated`, `controllers_unreadable`, or `containment_probe_failed`
when the probe or the startup check raised) into `containment_unavailable`
(503) at admission. In hard mode slices must be enabled and both the Crew slice and
the principal slice must apply; an accepted turn whose slice setup fails settles
without running instead of starting in the instance slice. In either mode, an
unreadable or malformed `config.json` keeps the limits already in force, and a
process with no valid limits yet fails closed. With a prerequisite missing, `runtime_start` refuses every runtime spawn and `session/new`
with `ContainmentUnavailable` (the backstop for entry points that do not reach the
gate). With it off the gate admits and the capacity answer says what holds.
`hard_limits` needs fair admission, which applies the limits: with
`admission_enabled` off and `hard_limits` on, nothing would apply them, so the
gateway fails closed with `admission_disabled` (every admission and every runtime
start refused, logged at ERROR at start) rather than running unlimited.

With the runtime fabric on, `hard_limits` also keeps every session off shared engines,
since a shared engine runs in the instance slice: the placement refuses it
(`shared_crew_hard_limits`), and each start gets an engine of its own in its person's
slice, under main's limits. An engine already shared when `hard_limits` is turned on
keeps the chats it has until they end.

### Defaults and API

`dashboard.shared_crew` (`config.sections_shared_crew`), bounded at parse
(`shared_crew_config_from`) and resolved by `effective_limits`:

| key | default | meaning |
|---|---|---|
| `admission_enabled` | false | fair admission; off is the single-operator default |
| `principal_concurrency` | 4 | root executions one person runs at once (1 to 256) |
| `crew_concurrency` | 0 | root executions Crew-wide; 0 is no Crew-wide limit (`NO_CREW_LIMIT`, 1024), so each person's own limit binds first (0 to 1024) |
| `containment_enabled` | true | per-person slices, applied only while admission is on |
| `hard_limits` | false | refuse work when the slices cannot be enforced |
| `tailnet_direct` | false | also listen on this machine's Tailscale addresses; only a literal `true` turns it on |
| `ssm` | false | also listen on a loopback port for AWS SSM port forwards, invite-only; only a literal `true` turns it on |
| `ssm_port` | 5477 | the SSM listener's loopback port (1024 to 65535) |
| `typing_idle_seconds` | 10 | idle seconds before another person's composer unlocks (3 to 60) |

An out-of-range integer is clamped and a wrong-typed value reads as its default, so an
edit can narrow or widen a limit but never remove one. The other limits are module
constants in `config.sections_shared_crew`: 8 subagents per person (twice the Crew
width Crew-wide), queue depth 16 per person and 64 Crew-wide, queue expiry 300 s,
deadlines 1800 s (root) and 600 s (child), 4 MiB per request, 30 session creates per
minute, 2048 MB accounted storage per person, and slice limits of 800% CPU, 24576 MB
memory and 8192 tasks per person and 2400% CPU Crew-wide. These are proof-of-concept
test targets measured on one host, not product commitments.

## 5. Collaboration

Presence (`collab.PresenceEntry`) is telemetry. It is bound to the connection's
verified actor, folds every tab of one principal into one entry, expires after
`PRESENCE_TTL_SECONDS` without a refresh, is rate-limited to one activity frame per
`ACTIVITY_MIN_INTERVAL_SECONDS` per connection (the one step down from a reported `typing` in the same session is exempt and goes at once, so a send ends typing for everyone), and is never persisted. It never
grants access or frees a slot. Draft text is never sent.

`presence.PresenceRegistry` implements it in memory. `dashboard.ws` reads the
connection's principal once, from `request[ACTOR_REQUEST_KEY]` on the upgrade
request (Unknown when none was published), and hands each `shared_crew.activity`
frame to `presence.handle_activity_frame`, which reads only `session_key`,
`activity` and the content-free `draft` flag, admits dashboard-user sockets only,
and only for a session the gateway has open. A refused frame (too soon, malformed, registry full) changes nothing and
is never answered with an eviction of someone else's entry. Disconnect and expiry
push a fresh `shared_crew.presence` frame for every session they changed; the
socket's status tick sweeps stale entries.

In the browser, typing is reported from the composer's user-edit handler
(`typingSignal.useComposerEditWithTyping`, which ChatInput calls only for the
user's own edits), not from the draft store: the store keeps one identity and a
session switch writes it too. The collab strip's `usePresenceReporter` listens to
that content-free signal and sends `typing`, then `viewing` after
`TYPING_HOLD_MS` without a keystroke.

#### Waiting for a draft

Presence also says, per connection and without content, whether that tab's draft
in the session is open, in every Crew, a personal one included. Each accepted
report states it: `typing` or `"draft": "open"` keeps it open, and any other
report closes it (`"draft": "empty"` is applied even inside the spacing). It lapses
with the entry (`PRESENCE_TTL_SECONDS`), goes with the socket, and stops counting
`DRAFT_IDLE_SECONDS` (60) after the connection's last `typing` report, so a missed
close cannot hold an app for longer. Only a person counts
(`typing_lease.can_hold`). The reporter puts `draft: 'open'` on every frame, the
keep-alive included, from a tab that has drafted since its last empty-draft
report, and forgets that on a session switch or remount: a restored draft counts
only once the person edits it. A composer the page clears itself (a slash command
or a knowledge search that takes the text) reports the draft empty. Nothing pushes
the flag.

An app page's `ChatEmbed` holds its draft as a kept draft (below) for its `slotKey`
(`app-sdk/draftReport.useEmbedDraftPresence`), not through the activity reporter: the
gateway keeps one activity entry per socket, and a chat page beside the embed shares
the tab's socket, so two reporters would overwrite each other's draft flag. The hold
lasts while the host page is shown (`useAppInfo().active`), the composer is not empty,
and since the embed last switched to that slot the person changed the draft (typing, a
picker, a follow-up option, undo or redo) or a failed send gave their text back, within
the last 60 seconds. A send or a clear empties the composer and releases it, as do a
slot switch, the host page hiding and unmount.

A page can also keep drafts for sessions it is not showing, several per connection:
the content-free `shared_crew.kept_draft` frame (`session_key`, `draft: open | empty`)
goes to `presence.handle_kept_draft_frame` from a dashboard user's socket only, and
`PresenceRegistry.keep_draft` holds it with no idle lapse until it is cleared, the
socket goes, or `KEPT_DRAFT_MAX_SECONDS` (4 hours) pass since its last `open` frame;
a new `open` frame restarts that window, so a page that never clears a draft cannot
hold `hold_for_draft` sends forever. It is held even for a session the gateway has not opened, because a
restarted gateway accepts sockets before its boot restore puts the slots back and the
page sends its kept drafts once, on open; `draft_hold.draft_open_seconds` counts a
draft only while its session is open. A connection keeps at most `MAX_KEPT_DRAFTS` (64) sessions. A kept
draft counts in `draft_open_seconds` as one renewed just now, never past what its
window has left. The browser's
`sharedCrewSocket.keepDraft` counts holders per session, sends only the first hold
and the last release, and sends every held session again when the socket reopens;
the app SDK's `useDraftReport` releases its holds on unmount. A hold the registry
refuses for a cap (`registry_full`) is answered on that socket alone with
`shared_crew.kept_draft_refused` (`session_key`, `reason`). The browser marks the
session refused, tells its holders (`useDraftReport(onRefused)`), and sends it again
when the tab releases another kept draft, a holder reports it open again, or the
socket reopens. While the embed holds a refused draft, `ChatEmbed` shows a
`partial` `ErrorNotice` above the composer (`appSdk.chatEmbed.draft_hold_refused`,
`sharedCrewSocket.keptDraftRefused`).

`GET /api/chat/slots` reads it live into each row as `owner_drafting`. It is not
on the pushed slot frames, which no lapse would refresh. An app or automation
`POST /api/chat` that sets `"hold_for_draft": true` is answered `409
{"error", "code": "owner_drafting", session_key, retry_after}` with a matching
`Retry-After` header (1 to 5 seconds) while a draft is open there, before the send
race, so nothing is accepted or queued; the caller retries. Any non-boolean value
is a 400 `invalid_hold_for_draft`, checked before a slot is made. A send without
the field, and every send a person makes, is never held (`dashboard.draft_hold`).

Who else is in the open session shows once, as initials chips at the end of the
composer's context row (`SessionPresence`, with the other chips beside the model
chip): at most three initials chips, each named by the person (accessible name and
hover title), then "+N". The chips never say who is typing, and a session with
nobody else in it draws none. The browser lists no approval or question
attribution in the transcript or above the composer. A pending approval or
question card carries a short label, "Raised by" and the name of the teammate
whose turn raised it (`useRaisedBy`), and nothing when the viewer raised it or the gateway answers
it by its approval mode. When another person settles a card this tab was showing,
or a click loses the race, the composer's status line says how it ended once
("Bob approved", `useResolvedElsewhere`); the next approval or question card, or
leaving the session, clears it. A rejection wears no success icon. Both
read only the decisions cache that the collab strip fills and `shared_crew.decision`
frames keep current, so a failed read is reported once, by the strip; a split pane
or crew page with no strip gets them from frames alone. Only cards this tab displayed count: decisions the
viewer or the gateway settled, a dismissed question, and ones settled before the
session opened say nothing.

A shared decision (`collab.SharedDecision`) is a tool approval or agent question that
every collaborator sees and any one may answer. `classify_response` decides a response
under the resolver's lock: the first response to see `pending` wins, a retry with the
winning `response_id` replays the same outcome, and any other response receives the
resolved decision with `already_resolved`. A resolved decision always names its
responder.

`decisions.DecisionRegistry` is that resolver: one in-memory, bounded record per
decision, with the classification, the side effect that settles the waiting future,
and the state write under one lock. A decision id is derived from what the card
already shows (`approval:<len>:<slot>:<request id>`, `approval-state:<id>`,
`question:<ask id>`), so every tab computes it without a lookup. A decision opens
the moment its card shows: a slot permission prompt in `chat_runner` (unless it was
declined at its append), a background approval in `ApprovalCoordinator.request`, and
a blocking or agent question in `QuestionCoordinator`. The initiator is whoever
started the asking turn (`decisions.running_turn_initiator`): for a turn opened by a
person's own `user` row, that row's `author` stamp (the slot's `_turn_row`, frozen
when the turn started; a message queued behind the turn writes its row on arrival, so
the newest user row can be a person still waiting). A dashboard send and the queue
drain hand the turn the row they wrote (`_current_message`), so a row another person
writes before the turn starts never becomes its `_turn_row`; for a turn that passes a
late approval on, the `author` stamp on its row, which names whoever started the turn that
asked; for a retry, the stamp of the turn it
retries (`_queue_recovery` carries it, and the retry is charged to that person, but never for a turn restored
from disk, whose author is not verified); for any
other turn (a nudge, a sub-agent completion) the newest user row's stamp, past any steer the person took back. For a
background approval it is the `Principal.system` of its source; the responder is the
request's verified actor. Every existing gate on the approve and answer routes runs
before the registry sees a response. A client that sends `response_id` gets 409
`already_resolved` with the decision on a lost race; a client that sends none keeps
the existing 404. A wait that ends through a path with no verified responder closes
the decision with an Unknown responder and `settled_by: "host"`, and an unanswered one
closes as `expired` or `withdrawn`. `settled_by` (`person` or `host`) is on every
decision: `host` when `settle_after_wait` resolved it (an approval mode such as trust
or YOLO, the no-request-id path, a channel resolver) or the responder is not a
verified human (an app token), `person` otherwise, an owner's dashboard click
included. A record without the field reads as `person`. Approval decision frames ride `broadcast_ws` like approval frames.

A session's own approval card (`POST /api/chat/slots/{slot}/approve`) is decided by
the owner, and so by every Shared Crew teammate, who passes the owner gate (§2 What a
teammate may do): approve, reject, the trust verbs, YOLO and a deny-rule override,
and `POST /api/chat/mode`. A teammate's decide names the live card it was clicked on
(`origin: "native"` with its `request_mid`); a decide by request id alone answers
them 404 `approval_target_required` (`slot_approval._shared_crew_teammate`). The
decision names the teammate as its responder. Any other non-owner dashboard session
keeps the owner gate's 403.

An agent question belongs to every collaborator. `collaborators.is_collaborator_request`
admits the owner (`is_owner_dashboard_request`) and a dashboard-user session whose
verified actor is a person a membership boundary admitted: provenance
`tailscale_serve` (allowlisted and pinned by the middleware), `tailscale_listener`
(admitted by the direct tailnet listener's `whois`). A
`tailscale_direct` peer (attribution only, on a widened bind), a Slack-allowlist
dashboard token, an app token, an internal caller and Unknown are not
collaborators and keep the owner gate's 403.
`GET /api/ask-question/pending`, `POST /api/ask-question/{id}/answer` and
`POST /api/ask-question/dismiss` accept every collaborator; opening a question
(`POST /api/ask-question`) stays owner-only. The card frames (`question_card`,
`question_card_resolved`) and the question decision frame go to the owner sockets
and to every collaborator socket (`collaborators.broadcast_to_collaborators`, which
reads the socket's `_shared_crew_actor`), the same audience the pending read has.
Nothing else the owner set receives reaches a collaborator socket. `GET /api/shared-crew/presence` and `GET /api/shared-crew/decisions` (in
`routes_collab`) answer the same state for a reconnecting tab.

Participants. A slot keeps who has written in it (`shared_crew.participants`):
one public principal and last-activity time per person, noted by
`slot_transcript.append` on a live user row whose server-stamped author is a
person. Unknown authors and Crew automation are not participants, and replayed
rows (`broadcast=False`) are not counted. The list is capped at
`MAX_PARTICIPANTS`, never dropping the creator; the people the cap drops are
kept by id (up to `MAX_DROPPED_IDS`, then counted), so one who writes again is
not counted twice. It is persisted under the metadata-line key `participants`
(`{entries, dropped_ids, dropped_more}`), read back on restore as a display
claim like a message row's `author` (agent-editable, so only well-formed person
principals with a finite time survive, and their labels go through
`redact_external_text`), and granted nothing: nothing but the rows' display may
read it, never presence or a permission. The slot projection and the owner's
`GET /api/members` row carry `participants` (creator first, then most recent) and
`participants_dropped`; the roster reads the live slot only, never a transcript.
The catalog row carries the stored people other than the creator as
`other_participants`, each read the same way
(`participants.other_participants_from_meta`); it is absent when there are none,
so a session only its creator wrote in lists as before. People lists them (see
*Observed collaborators*).
The session row draws up to three initials chips after the
creator byline under the byline's rule, then "+N" counting the rest and the
dropped; where that line floats beside the title (agent name off) and is too
narrow, whole chips drop from
the end ("+N" first) and at least one stays, while the group's accessible name
still gives the full count; the Bots roster draws the same chips after the Bot's name on a team
Crew (`ParticipantChips`). A session written before this field draws none until
someone writes in it again.

Message attribution. The session's creator is its default owner, shown on the
session row in the list (`SessionCreatorByline`). In the transcript a user message
the viewer wrote carries no extra label and keeps the filled bubble; a message
anyone else wrote, the session's creator included, is drawn in an outlined bubble
(`OtherSenderBubble`) and carries the sender's name (`MessageByline`,
`sharedCrewUi.bylineFor`), so a filled message without a name is always the
reader's own. The side follows the same rule, decided per viewer: only the
viewer's own messages sit on the end side; another person's message sits on the
start side with the agent's replies, keeping its outlined bubble and name so it
does not read as the agent's, and its actions and timestamp go with it. The row
marks itself `data-user-side="start"` and the transcript's row wrappers follow it
(`has-[[data-user-side=start]]:items-start`, in `ChatPage`'s transcript and the
SDK `ChatMessageList` that split panes, embeds and the crew window draw
through). The sides are logical, so a right-to-left locale mirrors them. The name
is shown once per run of one person's consecutive messages
(`sharedCrewUi.continuesAuthorRun`): a different author, a steer, or any drawn row
between them, such as an agent reply, starts a new run. A queued send's row
reaches open tabs as the drain's `queue_pop` frame, which the client rebuilds the
row from, so that frame carries the entry's server-stamped author too
(`chat_turn.queue_drain`); without it a teammate's queued message showed no name
until a reload. A send steered into a running turn carries the author the same way:
on its row, on its `steer_push` frame and on the entry a requeue drains
(`chat_delivery.steer_into_running_turn`'s `author`, set for a person's send by
`chat_send` and by a crewmate chat's steer-first send, `responsive_chat._steer_first`). A send still waiting in the queue carries it as well: the
`queue_push` frame and the queue listing name the entry's server-stamped author,
so a teammate's waiting message is not drawn as the reader's own before it drains.
Nobody stands in for the viewer (`sharedCrewUi.bylineSelfId`): the reader is
whoever the server names, by the viewer read (`/api/auth/me`) or by the mode
read's `viewer` (`MessageByline.useReader`). A message stamped with any id the
mode read lists for that same known reader (`viewer_ids`) is the reader's own,
as the list's You is: the owner writes under each local and tailnet id, so the
owner reading over Tailscale sees what they sent under a local id as their own.
That includes the crew window's sends, which a connected crew stamps with its
local owner id (only the hub's owner reaches a crew window, holding that crew's
owner credential). A Crew is known to attribute only
once its mode has answered, so its reader is then known too and the reader's own
message never moves across; if neither read names the reader, every stamped
message is named, the session creator's included. While it is not yet known whether the Crew
attributes (capabilities, mode or People has no answer), a stamped message is
drawn apart, unnamed, once the reader is known not to be its sender
(`MessageByline.otherSender`). With the reader not known either, a stamped
message is held: outlined rather than filled, left on the end side every user
row starts on, unnamed, and spoken by its stamp's name, never "You". It is then
neither claimed as the reader's own nor moved across as a teammate's, until the
reader is named or the Crew is known to attribute or not. The bubble, the
pinned card, the byline, the offscreen heading, the live-region speaker and the
find panel's sender label all read that one rule. A message with no stamp is
unchanged, and a personal Crew, one with
the preview off or one nobody else has joined shows no bylines at all. An Unknown author reads as Unknown.
A message an app sent is the exception: in every mode, and on a steered row too,
it reads "Sent by the <app> app" (`MessageByline.AppSenderByline`, the
`components.mcpApp.from_app` string), keyed on the gateway's `meta.turnActor:
"app"`, because an app holding a session grant writes into the owner's own chats
and its message would otherwise read as the owner's typing. The app is named from
its `app:<name>` system author, else from `meta.appLabel` (a steered answer), and
shown by the installed app's display name. A row carrying the mark without either
(a send that went through the busy-slot queue or the parked hold) reads "Sent by an
app".

### Typing lease

Product owner's decision (2026-10-18), replacing the earlier "no input lock"
non-goal: while one collaborator types in a shared session, every other
collaborator's composer is read-only, the way a shared document shows who is
editing a line. Owner: `shared_crew.typing_lease`.

Rules:

1. One lease per session (keyed by slot), held by one person: the verified
   connection principal the socket handler stamps, never a value from a frame. A
   person's tabs fold into one holder (`typing_lease.same_person`: the same
   principal id, or the local operator's machine-local subjects from
   `crew_mode.operator_ids`), so their other tabs stay unlocked. The lease and
   the send race read the gateway's owner id at each comparison, not when they
   are built: a messaging reconnect sets it from the saved `KIROCREW_OWNER_ID`
   while the gateway runs, and a tab signed in after that still folds with the
   operator's earlier tabs.
2. The first collaborator whose tab sends an accepted `typing` report with a
   non-empty draft acquires a free lease. Each later accepted `typing` report from
   the holder renews it. A typing report never takes a held lease away. Unknown and
   system principals never hold one.
3. The lease ends when the holder's send is accepted (`send_race.commit_request`
   calls `note_sent`), when a holder tab reports its draft empty
   (`"draft": "empty"`), when no holder tab has reported `typing` for the idle
   window, or when every holder tab that was typing closes its socket (tab close
   or disconnect). A plain step down to `viewing` (the tab's typing hold ran out)
   keeps it: the draft is still there and the idle window decides.
4. The idle window is `dashboard.shared_crew.typing_idle_seconds`, default 10,
   clamped to 3..60 (`SHARED_CREW_BOUNDS`). `typing_lease_for` reads it when it
   builds the registry, and a saved change reaches a registry already built through
   the dashboard's applier (`apply_configured_idle_seconds`, read through the preview
   gate off the loop), so it needs no restart; a lease's next renewal or expiry check
   uses the new window. A timer armed on the event loop at the
   earliest lease's idle end (`arm_idle_timer`) ends it on time; the socket status
   tick's presence sweep also sweeps leases.
5. The host enforces it. `send_gates._composer_locked_answer` runs before the
   send race: a dashboard user's send while someone else holds the lease answers
   409 `{"error", "code": "composer_locked", session_key, holder (public), lease}`
   and nothing is accepted. A steer into a running turn passes, and Stop is a
   separate route, so a locked collaborator can still steer or stop the turn that
   is running. A typed command (`/goal`, `/compact`) sent as a steer is queued, so
   it is held like any queued send. An app or automation send has no composer and is not held by
   the lease; it may ask to wait for a draft (*Waiting for a draft*).
   First-submit-wins (below) stays the backstop for the moment a lease ends.
6. A personal Crew never locks: the only person is the operator, who is always
   the holder's own person. The session creator has no priority; there are no
   roles.

The lease rides the presence channel and its rate limit: a `typing` report renews
only when `PresenceRegistry` accepted it, and an empty-draft report only releases,
so it applies even inside the spacing. Every change (acquired, ended) pushes one
whole-value `shared_crew.typing_lease` frame to every dashboard socket;
`GET /api/shared-crew/typing-lease?session_key=` answers the same body for a
reconnecting tab: `{schema_version, session_key, holder (public) | null,
holder_ids, expires_at, idle_seconds, ended}`. `holder_ids` lists every id that
counts as the holder, so a tab tells its own lease from someone else's without a
second read; `ended` names why a lease just ended (`sent`, `cleared`, `idle`,
`disconnected`, `taken_over`). Nothing is persisted: no draft text and no keystroke, only who
holds the lease, which of their connections are drafting, and when each last
reported.

Takeover requires `KIROCREW_SHARED_CREW_PREVIEW=1`; without it the route is
absent (404) and no frame carries a takeover field. A locked collaborator may
take the lease over with `POST /api/shared-crew/typing-lease/takeover
{session_key}`: a dashboard user (the same check as the lease read) whose actor
can hold a lease (`can_hold`), in a session the gateway has open.
`TypingLeaseRegistry.take_over` gives the taker the lease as if they had just
typed: a fresh idle window from that moment, held by a drafting entry
`takeover:<principal id>` until one of the taker's own tabs reports `typing`,
which then stands for them (clearing that draft ends the lease as usual). The
previous holder's drafting connections stop counting, so their later `typing`
reports leave the lease alone. A free lease, or one the caller already holds,
changes nothing and answers the current state. The frame that announces a
takeover is the normal whole-value body with `ended: "taken_over"`,
`taken_over_from` (the previous holder, public) and `taken_over_from_ids`
(every id that counts as them); the route answers the same body. No other
frame and no lease read carries those two fields. The draft is never read,
sent or cleared, on either side.

In the browser (`usePresenceReporter`), a keystroke repeats `typing` once per
spacing while keystrokes continue, so a trailing report lands after the last one;
an edit that leaves the draft empty, and a send, report `draft: 'empty'` at once.
`useComposerTypingLock` reads the lease and the viewer; when someone else holds
it, ChatInput's `typingLock` turns the box read-only (not disabled: the draft
stays as it was, and so does focus), gives its text column the look of a
disabled input (hover fill, editor at 40%,
not-allowed cursor; the draft can still be selected and copied), replaces the button row with
`TypingLockBanner` ("<name> is typing…", the only place typing is named; the
box's placeholder stays empty; a line beside Take over says Take over types in their place and their draft stays with them), and keeps only Stop and Steer for a running turn.
When the lease ends the box unlocks in place. A send refused `composer_locked` restores the draft and records the refusal
(`api/typingLease.noteComposerLocked`), which starts a fresh lease read; the
lock shown is always the server's latest answer, never the refusal's copy.
With the preview on (`sharedCrewPreviewOn`), the banner also has Take over;
pressing it posts the takeover and then re-reads the lease, so the taker's box
unlocks on the server's answer. The takeover reply is never cached itself: a
newer lease frame can arrive before it and must win. A failed takeover shows an inline
`ErrorNotice` with the agent hand-off under the banner. A tab whose viewer is
in the frame's `taken_over_from_ids` shows "<name> took over typing" in the
banner instead of "<name> is typing…"; its box locks like any viewer's and
its draft stays.

### First submit wins

POC choice, not an approved product contract: revision-based compare-and-set
(`shared_crew.send_race`). With the typing lease in place it settles the sends the
lease does not hold: a send at the moment a lease ends, an app or automation send,
and a steer into a running turn. The boundary between a refused race and accepted work
waiting for capacity stays open; this is the shape the POC ships to exercise it.

Each session (keyed by slot) has a send revision, the count of accepted sends.
`GET /api/shared-crew/send-state?session_key=` answers `{schema_version,
session_key, revision, last}` and every accepted send pushes the same body as a
`shared_crew.send_state` frame. A send carries the revision its tab last saw as
`base_revision` and a per-send `Idempotency-Key`. A send's base is the revision its tab knew at the press, for a steer into a
running turn too, so a frame that lands after the press never raises it. A tab reads
the send state for every open session whatever the capabilities, and a send whose
revision was unknown at the press joins that read (`ensureSendRevision`, up to 1.5 s), then goes without a
base. A composer send whose revision was known posts in the same run as the press: an `await`
there lets React draw the whole page before the POST leaves. Since a send can wait for it, a session's first send-state read is a front read
(`api/readGate.ts`): a page load has about thirty reads in line, and in line order a message
sent in the first seconds left only after them, or after the 1.5 s. A session the send itself creates starts at revision 0. A frame or a read
only raises the tab's revision; a `send_race` conflict answer replaces it with the
host's `current_revision`, even when lower, so a tab open across a host restart
(the host counts from zero again) recovers on its first conflict and Send now goes
at the host's revision.

`chat_send` settles the race (`send_gates._settle_send_race`) after the empty-message guard
and before the responsive, steer, busy-queue, sub-agent-hold and new-turn branches,
so a losing send reaches none of them. `SendRaceRegistry.claim` decides, in order:

1. while another claim on the session is pending, wait for it to settle (bounded by
   `SETTLE_WAIT_SECONDS`; past it this send is refused as `send_pending`: no winner
   and nothing accepted, since the pending send may still be released);
2. a key this principal already won with is a replay: the admission replay answers
   when it has one, else `{ok, replayed, send_revision, message_id}`; nothing is
   accepted again, so a retry after a lost winner response never runs twice;
3. no `base_revision` (app token, script, old client): not compared;
4. a session with no accepted send since process start accepts any base, and its
   next revision continues above that base;
5. otherwise the earliest send accepted after the base by a DIFFERENT principal
   makes this send lose. One person's own tabs never race each other, so a
   single-operator session behaves as before.

A granted claim is pending until the branch that records the send commits it (the
user row, the queue entry, the steer or the responsive accept); `api_chat` releases
an uncommitted claim in a `finally`, so a send refused for capacity, a closed
session or any other reason never makes a collaborator lose to nothing. Commit bumps
the revision by one and records `{revision, principal, message_id, accepted_at}`.
`message_id` is the user row's `mid`, else the queue id, else the client `sendId`.

A loser answers 409 `{"error", "code": "send_race", session_key, current_revision,
winner: {revision, principal (public), message_id, accepted_at}}`; a send refused
past the settle wait answers the same shape with `"code": "send_pending"` and
`winner: null`. Nothing was accepted: no row, no queue entry, no steer, no turn.

The browser restores a refused `send_race` or `composer_locked` draft to its
session's draft store. `StableChatInput` subscribes to that store and passes the
text as a value prop across the memoized editor boundary, so recovery redraws the
textarea even when its other props stay unchanged.

Send now is a new send with `send_now: true` and `base_revision` set to the
conflict's `current_revision`. `send_now` forces `steer` off, so it goes through
normal fair admission and may queue behind the running turn or a capacity limit;
it can lose again if yet another send landed first.

Everything is in memory and bounded (`MAX_SESSIONS`, `HISTORY_PER_SESSION`). A tab
that never learned a revision sends none and is not compared.

## 6. Wire shapes

### HTTP

| Route | Answer |
|---|---|
| `GET /api/shared-crew/capabilities` | `Capabilities` |
| `GET /api/auth/me` | gains `principal` (`Principal.to_public_dict`) |
| `GET /api/shared-crew/sessions?creator=&q=&cursor=&limit=` | `SessionPage`; each item carries `attribution` |
| `GET /api/shared-crew/people` | observed collaborators with usage (`is_owner` per row, `tailscale_share` rows), and the directory state. With the preview off it reads no session catalogue and no Tailscale daemon, so it lists no session creators and no sharees, only people this process saw; the dashboard does not request it then |
| `GET /api/shared-crew/mode` | the mode body (§2 People and setup modes), with `viewer_via` and `owner_label`. With the preview off it reads no session catalogue, so no session creator makes the mode `network`; it is `network` then only through a set-up sharing path, a relay team Crew or another person seen on a request, which is what `sharedCrewInUse` reads from the cache the chat strip fills (the strip reads the mode with the preview off, once per chat). The chat page's fallback to the first chat issues the same read before it picks (`useSharedCrewLanding`) |
| `GET` / `PUT /api/shared-crew/preview` `{enabled}` | owner only, registered with the preview off: `{enabled, active, env_override, restart_required}` (Release gate) |
| `GET /api/shared-crew/capacity` | `CapacityResponse` for the viewer, plus `start_now` `{in_use, max}` and `crew_concurrency_set` (§4 Start now) |
| `GET /api/shared-crew/work?session_key=` | public `AcceptedWork` list, for that session or, with no `session_key`, for the viewer's own budget. The owner and a teammate read any session; a request token auth passed with no app claim is not judged by this gate; a dashboard session that is neither the owner's nor a teammate's (a messaging allow-list link) is refused 403 `owner_only` with or without `session_key` (401 `stale_session_reauth` for a bootstrap session from before an owner id was set) (`require_owner_for_dashboard_caller`, audited as `shared_crew.work_list`); an app token reads only its own list (403 `app_token_not_allowed` with `session_key`) |
| `POST /api/shared-crew/work/{work_id}/cancel` `{expected_revision}` | the next `AcceptedWork`, or 409 with `current`. The owner and a teammate cancel any work; a request token auth passed with no app claim is not judged by this gate; a dashboard session that is neither the owner's nor a teammate's is refused 403 `owner_only` for every kind of work (401 `stale_session_reauth` for a bootstrap session from before an owner id was set), before the body or the work id is read, as `/api/chat/slots/{slot}/stop` refuses it (audited as `shared_crew.work_cancel`); an app token is refused 403 `app_token_not_allowed` |
| `POST /api/chat/slots/{slot}/start-now` `{work_id}` | machine owner only: 200 `{started: true, forced, start_now, work}` (`over` when `forced`), also when the turn was already admitted; 409 `not_queued`; 429 `start_now_limit` with `start_now`; 503 `memory_floor`; 500 `runtime_error` when the admission write failed or the admission service could not load; 403 `owner_only` (a teammate, an internal caller, any other non-owner) or `app_token_not_allowed`; 404 `slot_not_found` (§4 Start now) |
| a chat send | 200 when admitted, 202 with `work` when queued, 429 / 413 / 503 with `error_body`; 409 `send_pending` (`winner: null`) when another send to the session is still pending past the settle wait |
| an approval or answer, with `response_id` | the `SharedDecision`; 409 `already_resolved` with it on a lost race |
| `GET /api/shared-crew/presence?session_key=` | the session's `PresenceEntry` list (dashboard users only) |
| `GET /api/shared-crew/decisions?session_key=` | the session's `SharedDecision` list (dashboard users only) |
| `GET /api/shared-crew/send-state?session_key=` | the session's send revision and last accepted send (dashboard users only) |
| a chat send with `base_revision` | 409 `send_race` with `winner` and `current_revision` when another principal's send was accepted after it |
| `GET /api/shared-crew/typing-lease?session_key=` | who holds the session's typing lease (dashboard users only) |
| `POST /api/shared-crew/typing-lease/takeover` `{session_key}` | requires `KIROCREW_SHARED_CREW_PREVIEW=1` (else 404): the caller takes the lease; the new lease body, with `ended: "taken_over"`, `taken_over_from` and `taken_over_from_ids` when it moved; 403 `forbidden` (not a dashboard user) or `not_admitted` (actor cannot hold a lease), 400 `invalid_session_key`, 404 `unknown_session` |
| a chat send while someone else types | 409 `composer_locked` with `holder` and `lease`; a steer into a running turn is not held, a typed command is |
| `GET /api/shared-crew/tailscale/invites` | owner: `connected`, `tailnet`, key expiry, `invites`, `members`, `sync` (§2 Tailscale invites) |
| `POST /api/shared-crew/tailscale/invites` `{emails, multi_use, alias, avatar_id}` | owner: the created `invites` |
| `POST /api/shared-crew/tailscale/invites/{id}/resend` | owner: `{resent: true}` |
| `DELETE /api/shared-crew/tailscale/invites/{id}` | owner: `{revoked, member_removed, closed_connections}` |
| `GET /api/shared-crew/ssm` | owner: SSM listener state, the teammate command and link base, `tools`, `invites` (§2 AWS SSM invites) |
| `POST /api/shared-crew/ssm/invites` `{alias}` | owner: `{invite, url, command, local_url}`; the `url` carries the credential and is returned once |
| `DELETE /api/shared-crew/ssm/invites/{id}` | owner: `{revoked, closed_connections}` |
| `POST` / `DELETE /api/shared-crew/tailscale/credential` | owner: connect `{key}` or remove the key; the status body, never the key |
| `POST /api/shared-crew/tailscale/avatars` `{data_base64}` | owner: `{avatar_id}` |
| `GET /api/shared-crew/tailscale/avatars/{avatar_id}` | any dashboard user: the image |
| `PUT /api/shared-crew/people/{user_id}/display` `{alias, avatar_data_base64?, clear_avatar?}` | a person the direct listener admitted, or the owner (no app token, no restricted session, no non-owner dashboard link session): `{user_id, alias, avatar_id, audited}`; `404 unknown_person` for a user id this Crew has no login for; avatar refusals as for invites (`avatar_type`, `avatar_too_large`, `avatar_limit`) |

Browser-bound principals use `to_public_dict` (no issuer or subject), except a
message's author stamp, which adds the principal's `provider` (`attribution.author_stamp`,
see Who may edit a message); browser-bound
work uses `AcceptedWork.to_public_dict` (no idempotency scope, lease or fencing ids).

### Session list filter

`SessionQuery.from_query` parses `creator` (`all`, `mine`, `unattributed`, its older
spelling `unknown`, or a principal id), `q`, an opaque `cursor` and `limit` (clamped
to `SESSION_PAGE_MAX`). The filter
runs on the server before pagination. `mine` resolves against the authenticated
viewer, and never matches for an Unknown viewer. The filter is discovery, not access
control. `SessionPage.total_matching` counts every session the filter passes across
all pages; `hidden_by_filter` counts the sessions it excluded.

### WebSocket

The server pushes whole-value frames: `shared_crew.presence`, `shared_crew.work`,
`shared_crew.decision`, `shared_crew.capacity`, `shared_crew.send_state`,
`shared_crew.typing_lease`, `shared_crew.memory_change` and `shared_crew.people`
(`{type, user_id}`: someone changed a person's display name or picture, and People
refetches) (`collab.SERVER_FRAMES`). With `KIROCREW_SHARED_CREW_PREVIEW=1`, the
`shared_crew.typing_lease` frame announcing a takeover adds `taken_over_from`
and `taken_over_from_ids` beside `ended: "taken_over"`. The
client sends `shared_crew.activity` with a session, an `Activity` and, when the
tab's draft is empty, `draft: "empty"`. The activity frame carries no principal and
no text; the server stamps the connection's actor and ignores anything else. On reconnect the client refetches the HTTP state and treats the next frames as
authoritative. Send-state snapshots are not cancelled by send-state frames: a send
already waiting on the snapshot keeps its original revision, while revision-aware
structural sharing retains the newest value in the query cache. Presence and work
frames invalidate People, and sidebar slot, history and catalog changes invalidate
People.
The client never resubmits a send on its own.

## 7. UI states

The sharing surfaces require the Feature preview on the gateway (the variable or the owner's stored choice):
the Settings > People tab (with its connection sources and invite dialog) and the
direct tailnet link in the phone dialog render only while
`GET /api/shared-crew/capabilities` reports `shared_crew_preview: true`
(`sharedCrewUi.sharedCrewPreviewOn`). A missing field, an older gateway or a
failed read keeps them hidden, and no browser setting turns them on. The sidebar
identity row follows the team-attribution rule of §2 People and setup modes; it
owns no read failure (the read notices at the top of the session list do).

Shared Crew query failures render through `ErrorNotice`. A failed refresh keeps
cached content mounted, including invite emails, name, picture and API-key drafts,
the "Started by" selection, queued sends and collaboration state. An
initial failure without data shows the error alone; optional routes returning
404/null still mean unavailable, not failed. An unreadable mode remains an error.

People and the invite dialog offer retry beside cached form content and
omit the agent hand-off to protect its drafts. Initial failures and read-only
surfaces offer the hand-off. The phone dialog owns its capability-read failure;
the session list's read notices (`SharedCrewReadNotices`) own capabilities, mode and People failures for the sidebar.
The open chat's collaboration strip also owns those reads for message bylines and
the viewer/typing-lease reads for the composer, including when the sidebar is
closed, so notices never repeat per message. The one queued-send label owns work
and capacity failures whether or not its last successful read contains queued work.
`SharedCrewReadFailures.test.tsx` exercises these query consumers together.
The People Remote Control card reports a failed connection-method read with an
error and retry, retains cached methods, and reserves unavailable copy for a
successful empty response. Its hand-off stays off beside the invite/key drafts.
The shared phone hook exposes its query without changing the navigation rail.

Invite and credential inputs cannot change during submission. Removing a key
also locks the invite draft until the confirmed disconnection settles. An avatar upload
must settle before an invite can be submitted, and cannot replace a picture while
that invite is pending. Invite creation and key
removal acquire a synchronous submission latch before their asynchronous guard or
confirmation. The latch releases on cancellation or mutation settlement; failed
submissions keep the draft for retry.

No list of accepted work renders above the composer, in any state or Crew mode. A
running turn shows as the chat's own running turn (its stop button), and a finished
or ended one as its transcript. The one Shared Crew work state with its own line is a
chat turn the host holds for capacity: while the slot row says `admission_queued`,
the user message `queuedAdmissionRow` picks carries a small "Queued" line with its own Cancel (`QueuedSendLabel`), whose
tooltip names the personal or Crew-wide limit. Cancel sends `POST
/api/shared-crew/work/{id}/cancel` at the shown revision once; a stale click adopts
the current record. After the slot leaves admission, `queuedLabelRow` keeps the label
mounted on that row, with no Queued line, until a newer send, so a 409 can still show
"Not cancelled". A busy session's queued sends stay the queue stack's rows.

A chat the Crew's host cannot start because it has no OS sandbox
(`meta.code: host_sandbox_unavailable`) renders for the machine owner as any other
error row: the full diagnostic, with Resume. For anyone else
(`useViewerIsNotOwner`, the host-owner split of §2, never the owner gate) the row
is one line, "This Crew's computer can't start chats right now. Ask <owner> to
check it.", where <owner> is "<name> (Crew owner)" with the mode route's
`owner_label`, or "the Crew's owner" when the route is unavailable or that label is
only this machine's name (`owner_label_is_machine`), and a Copy
details button that copies only the code and the failure time
(`host_sandbox_unavailable <ISO time>`). The row offers Resume to a teammate only
when the refusal was momentary (`meta.retryable`); otherwise the next start meets
the same host and fails the same way. A momentary row's line says so instead of
naming whom to ask: "This Crew couldn't start this chat just now. Press Resume to
try again." For the same reason the composer withholds
its own Resume while the newest error row is a non-retryable
`host_sandbox_unavailable` one (`transcriptRenderers.newestErrorOwnsRecovery`).
The sidebar's interrupted-session count is unchanged.

| State | Shown as | Draft |
|---|---|---|
| `submitted` | the sent bubble | sent |
| `queued` (chat turn, slot `admission_queued`) | "Queued" and Cancel on the waiting turn's user bubble | sent |
| `admitted`, `running`, `cancelling`, `reconciling` | the chat's running turn | sent |
| `completed`, `failed`, `expired`, `cancelled`, `unknown_outcome` | the transcript; no extra label | sent |
| `rejected` | refusal notice by the composer, with whose limit and the next step | restored |
| lost send race (`send_race`, never an `OperationState`) | notice above the composer: "X sent first", "Send after X's message" (the Send now action; it does nothing while a new chat is being made, as Send is held then), Dismiss; no bubble or error row | restored |
| someone else typing (typing lease, never an `OperationState`) | composer read-only, button row replaced by "X is typing…"; Stop and Steer stay for a running turn; with `KIROCREW_SHARED_CREW_PREVIEW=1`, a Take over button | kept, read-only |
| someone took the lease over from this person (preview only) | composer read-only, "X took over typing" in the banner, Take over to take it back | kept, read-only |
| this person took the lease over (preview only) | composer unlocks once the lease is re-read | kept, editable |
| a takeover fails (preview only) | inline `ErrorNotice` with the agent hand-off under the banner; still locked | kept, read-only |

A memory change in a shared Crew shows in its session as one info notice row
("Bob changed a Crew preference: Always reply in English"). The row lands
mid-turn and stays in view after the turn ends: a collapsed turn never folds it
with the steps (`TurnBlock`'s `isAlwaysVisible`). The frame is kept in
the client cache, newest first, at most 20 (`sharedCrewKeys.memoryChanges`).

People names everyone by the identity their source verified, each row with that
source's chip (§2 People and setup modes), and has no approval list and no Approve
or Dismiss control: each source decides who gets in. The owner-only invite flow
(`InviteEntry` on each source card and its dialog in `TailscaleInvites.tsx`, theme
tokens, rows wrap at narrow widths):

| State | Shown as |
|---|---|
| first invite while nobody else has access | a one-time confirm naming who can open the Crew (anyone Tailscale access rules let reach this machine), the session and Crew memory counts, a laptop note on a laptop host, and where to stop sharing (remove them in People or from the tailnet; worded per sharing path) |
| the first-share acknowledgement fails | the invite still runs; its row shows the server's `first_share_ack_required` refusal |
| the direct link's Copy is refused by the browser | an inline `ErrorNotice` with the agent hand-off; the link stays selectable in its field |
| Remove key | a confirm, then `DELETE .../credential` with the irreversible-confirm header |
| teammate | the card's invite button disabled, with a lock and "Only the owner of this Crew can invite people." |
| a gateway without the routes | nothing |

### Team Crews in the Crew switcher

The Crew switcher's relay group is headed "Remote Crews"
(`components.relayCrews.group_team_crews`); the Notifications page names the
relay channel (`system.relay`) with the same string. It is one list with the
SSH, SSM and Fargate Crews this dashboard reaches itself: while the relay group
shows, those rows sit under the same "Remote Crews" heading, above the relay rows,
and the group draws no second heading (there is no "My Crews" group). Each such
row's second line reads "Private · <source>" with a lock icon, the source being
the row's SSH / SSM / Fargate tag, then its host. An SSH Crew's own pane reads
the source from the `transport` its window relays with each tab (`HostTab`); a
window that relays none shows the host alone. Each relay row's second line reads
"<type> · <status>": a `TEAM` Crew is "Shared" with a group icon (lucide `Users`),
a `PERSONAL` Crew is "Private" with a lock icon (lucide `Lock`), and any other type
shows its raw value with no icon. The "Shared with me" section on Remote Crew reads the
same two type strings; it lists every entry but `PERSONAL` ones, which are rows of
the page's "My Crews" section, or, where the page has none, of a "My Crews" section
`SharedCrewsCards` draws above it, only when there is one. The relay rows leave out the personal Crew this gateway
itself hosts: `GET /api/relay-viewer/crews` drops the `PERSONAL` entry whose
endpoint ID is the one this Crew's lease named
(`RelayTunnelProvider.own_endpoint_id`, kept while the host connection is down,
empty until the first lease answer of a run). It is matched by endpoint ID alone,
so a second machine of the same name stays, and the list read on another machine
still names it. A `TEAM` Crew's own row stays. The signed-in account line ("Signed in with ...") sits
under the heading. When the dev relay domain setting
(`tunnel.relay_viewer_relay_domain`) alone left listed Crews out
(`relay_viewer.cps.CrewList.off_domain`), `GET /api/relay-viewer/crews` sends
`offDomain`, their count, and the group and the "Shared with me" section show a
notice naming that setting in place of the empty line. Each online row's one visible action is a small
Connect (accessible name "Connect <name>"); an offline row shows none. Connect
hands only the endpoint ID on. In the desktop app the shell (`relayCrewAPI.openPane`)
shows the Crew as a tab in the main window, under the local top bar; another
dashboard window hands the open to the main window, and a shell without the pane
calls opens a window of its own. In a browser the dashboard opens a new tab and
the gateway (`POST /api/relay-viewer/browser-open`, owner-only, direct local
request only) mints the token, keeps it, and relays the Crew on an origin of its
own per open, `http://kcr-<sid>.localhost:<port>` (`relay_viewer/browser_origin.py`).
Once the open is redeemed, a request whose cookie is missing or wrong, one that is not
valid UTF-8 included, gets the closed page (401) and a `denied` SEL row.
The gateway dials the relay through the proxy the environment names (`HTTPS_PROXY`,
`NO_PROXY`; `relay_client/proxy_env.py`'s `env_proxy_for`), as the Crew list and lease calls do.
The value is normalized by `http_proxy.usable_proxy`: a bare `host:port` gets `http://`, and a
`socks5://` or schemeless password-bearing value raises `ProxyUnavailable`, so the dial fails
naming that reason instead of handing aiohttp a value it cannot use.
Each relayed page gets one gateway-served same-origin script (`/.kcr/watch.js`)
that holds `/.kcr/alive` open; the gateway answers it the moment the open is
dropped (sign-out, sign-in, account change), or the sign-in it compares on each
hold has changed, and the tab then loads the closed page in place of the old
one. The dashboard cannot close the tab itself: it cut the tab's `opener`.
The gateway's shared relay session keeps no cookie jar, so no upstream cookie
reaches another Crew, app or account.
Only a click connects one: nothing connects when the list loads, when the menu
opens or when the dashboard reloads.

In the desktop app a relay Crew's window or pane does not keep sending a token
the relay refused. A main-frame 401 or 403 mints a new token once and reloads; a
second one within 30 s stops renewal (`SIGN_IN_FAILED`,
`electron/relay-crew-renewal.js`).
The window reports that status from the network hook or, for a reload the page's
service worker answers, from `did-navigate`, once per load either way
(`electron/relay-crew-window.js`).
A renewal stop with a notice (`NOTICE_FOR_CODE`, `electron/relay-crew-notice.js`)
replaces the page with it: "currently unavailable" for `CREW_OFFLINE`, "no
longer have access" for `CREW_ACCESS_NOT_GRANTED` and `ACCESS_DENIED`, "remote
access ... is turned off for this account" with Check again for
`REMOTE_ACCESS_DISABLED` (the organization does not allow remote access), and
"refused access to this window" with Check again for `SIGN_IN_FAILED`. A page
that lands on a 401 or 403 after its renewal stopped with no notice up mints
again, as choosing its row does; a refused mint for a page still on the relay's
error page shows the unavailable notice (`electron/relay-crew-open.js`).
While the unavailable notice is up, the window runs Check again by itself every
30 s (`AUTO_CHECK_S`), or after a throttled check's longer `retryAfter`, so a
host that was only restarting reconnects with no click. That reconnect reloads
the window where it is and never focuses it, unless the person chose the Crew,
Reload or Check again while it was in flight. The new renewal starts with the window's last reported
visibility, so a hidden one still parks. The other notices wait for the person.
A refused automatic check leaves the notice on screen as it is, keyboard focus
included. One that finds the account changed (`SIGN_IN_CHANGED`) closes the
relay Crews opened under the old sign-in, never one opened under the new one.

### A relay Crew tab's top bar (desktop app)

With a relay Crew tab in front, the window shows that Crew's own bell, credit
and resource readouts, search and navigation, drawn by the Crew's page inside
its pane. The window's own bar above it keeps to the tab strip. Two rows, and
three parts that ship apart (the desktop shell, the local dashboard the gateway
serves into it, and the remote Crew's page), so each is safe beside an older
copy of the others. Whenever one of the three is older, the window is the one
from before this section: the local bar whole, and no header in the pane.

| Desktop shell | Local dashboard | Remote Crew's page | What the window shows |
| --- | --- | --- | --- |
| new | new | new | the tab strip row, then the Crew's own header |
| new | new | older | as before |
| new | older (asks for no header) | new | as before: the shell sends no header token |
| older (no header token) | new | new | as before |

- **Who asks.** The local dashboard asks on each pane open:
  `relayCrewAPI.openPane` and `prewarmPane` take a fourth argument, `ownHeader`,
  and the dashboard always passes `true` (`PANE_OWN_HEADER`,
  `lib/relayCrewPanes.ts`). The preload and the IPC handler each keep only
  whether it was the literal `true` (`electron/preload.js`,
  `electron/ipc-registrar.js`). A dashboard from before this passes nothing, so
  its panes are never asked for a header and never read for one.
- **The page's half.** For a dashboard that asked, the shell appends the whole
  user-agent token `kiroCrewRelayPaneHeader` after `kiroCrewRelayPane` on the
  pane's page (`electron/relay-crew-window.js`). A page that reads both
  (`isRelayCrewPaneHeader`, `utils/offlineReason.ts`) draws `ShellHeader` in the
  pane form: everything its header has in a window of its own except the Crew
  switcher, since the window's tab strip sits one row above. It marks that header
  `data-relay-pane-header`, and the header is never a window drag region
  (`styles/shell-chrome.css`). With the pane token alone the page leaves its
  header out and its header row takes no height. Both tokens are layout only:
  any page can claim them, and they decide nothing the page trusts. Each is a
  fixed string, the same for every user, and the remote host receives it in the
  `User-Agent` header of every request the pane's page makes. The page is told one
  thing more, this dashboard's Do Not Disturb (`setHostDnd`: a time and a
  boolean), so its routine sounds keep quiet with it. Nothing else is sent to
  that page or its host: no Crew list, address, notification or figure.
- **The shell's read.** The pane's page has no preload and is another Crew's, so
  it is not trusted. Main reads one expression from it with `executeJavaScript`
  (`PANE_HEADER_READ`: is there a `header[data-relay-pane-header]`) and keeps
  only whether the answer was the literal `true`; an error, a rejected read or
  any other value is `false`. It reads after every load (every 100 ms for up to
  3 s, until true), after an in-page navigation, when the page is first drawn,
  and once a second while the pane is the tab in front; reads are at least
  100 ms apart whatever the page does. A new document (`did-navigate`), a failed
  main-frame load and a lost renderer set it back to `false` at once. One
  document may take its header back three times; after that the answer stays
  `false` until the next document, so a page cannot make the local bar's
  controls come and go. A change goes to the dashboard that opened the pane as
  `{ type: "header", endpointId, header }`, where `header` is a boolean, and
  the current answer is sent again each time the pane comes to the front
  (`relay-crew-open.js`; `preload.js` reads `header` from that event type only).
  No text and no other value crosses from the page to the shell or the dashboard.
- **The Crew's waits.** With Smart notification on, the local bell lists what
  waits on the person on each loaded relay Crew and answers it there. That does
  not come from the page: main asks the Crew's gateway itself
  (`electron/relay-crew-inbox.js`), in the pane's session and with its token,
  from a closed route list, and only for the main window's local dashboard that
  opened the pane (`relay-crew:inbox`). Main has the text of a read redacted by
  this gateway (`POST /api/relay-viewer/redact`, owner only, asked in the
  dashboard's own session), so the dashboard gets a status and a redacted JSON
  body, never the token or the address, and draws it as a peer's
  ([app-notifications](app-notifications.md#waits-on-the-persons-other-crews)).
- **The local bar's half.** `RelayCrewPaneHost` records the event in
  `instances.relayHeaders`; `relayHeaderInFront` is true only while the relay tab
  in front is on that list. Until then, and for Local, an SSH Crew, a relay Crew
  whose page is older, and a pane that reloaded and has not been read again, the
  local bar is whole. While it is true `ShellHeader` keeps an allowlist: the Crew
  tab strip, the window's own application menu (Windows and frameless Linux) and
  window-controls clearance, the theme's backdrop, and the update pill. The
  history arrows, search and command bar, focus-mode toggle, readout capsule
  (connection, resource chip, metrics, Kiro usage and sign-in), offline and
  metrics notices, Explore, extension widgets, the feedback pill and the phone
  bar's menu button and chat title slot are left out. The local gateway's state
  is still spoken, by a visually hidden status region. The flag decides that and
  nothing else: not which tab is in front, not what a pane may load, no trust.
  A page that claims a header and draws none costs that tab the local bell's
  button, and nothing more.
- **The local bell.** Its button is left out; the rest stays mounted, so the
  notification sheet's hook, the banner the sheet portals and the dock badge
  effect keep working for the local Crew. A local note still raises a banner
  over the relay tab as before (a critical card hides the pane; any other card
  does not), and a tap on it still brings the local Crew forward and opens its
  sheet on that note. The update pill does the same before it opens Settings,
  above any relay tab.
- **Not covered.** The local side panel that stays open beside a relay tab, and
  the local nav rail under the pane, are unchanged. While a local menu or dialog
  hides the pane, the bar stays as it was.

Changing the layout: what the pane form leaves out is `paneForm` and what the
local bar keeps is `tabStripOnly`, both at the top of `ShellHeader`
(`shell/topbar/shellHeader.tsx`); the pane header's row is the shell grid's
ordinary 42 px header row (`App.tsx`).

## 8. Capabilities

`Capabilities` reports what this Crew can back. Every field defaults to
`unavailable`, so a build that wires nothing claims nothing. `containment_level`
states the effective guarantee (`hard`, `best_effort`, `none`), never the configured
intent. `membership_link` is an id from the closed `MEMBERSHIP_LINKS` set, never a
URL taken from config or a peer.

### Aggregation

`capabilities.register_capability_source(name, fields, source)` is how a behaviour
module speaks for a field; the gateway wires the registrations at startup.
`aggregate_capabilities` combines them conservatively:

- A source answers only for the fields it declared. A name registers once.
- A source that raises, or returns anything but a `CapabilityContribution`, makes
  each declared field `unavailable` with reason `source_failed`.
- Two sources on one field: the weaker state wins (`unavailable` < `disabled` <
  `degraded` < `available`), and the weaker `containment_level` wins.
- `containment_level` is `none` unless `containment` is `available` or `degraded`.
- Two different membership links leave the link empty.

A source answers from state it already holds; it does no I/O on the request path.

`GET /api/shared-crew/capabilities` (`routes_capabilities`) answers
`Capabilities.to_dict()` plus these additive keys, states and reasons only, sent
`no-store`:

- `reasons`: field to `no_source` or `source_failed`, or for `attribution` the
  forwarded-identity gap (`platform_unprovable`, `daemon_same_user`,
  `daemon_not_found`, see Derivation). A source names a reason in
  `CapabilityContribution.reasons`; the weakest answer's reason is reported;
- `setup_paths`: each shared-access setup path (`access.SETUP_PATHS`: `tailscale`,
  `kiro_login`) to `{state, reason}`. Tailscale reports what the
  gateway resolved at start (`access.note_tailnet`): `available` once Tailscale access
  is on and the tailnet name resolved, or once identity trust with an allowlist is on
  (`tailscale serve` set up by hand), `degraded` (`tailnet_unreachable`) when it is
  on without a name, else `not_configured`. The other paths report
  `not_in_this_build`;
- `keep_awake`: `state` (`available` | `unavailable`), `reason` (`no_backend`,
  `unsupported_platform`, `not_checked` until the post-start probe has run),
  `backend`, `laptop` and `laptop_reason` (`battery_present`, `no_battery`,
  `unknown`), from `host_power.note_host`, which `host_power.probe_after_start`
  runs in a background task after the listener is up (see Who gets in, Keep awake).

The People page (`PeoplePanel.tsx`) reads, top to bottom, in every mode but `invalid`:

1. "Connection sources" (`PeopleSources.tsx`, §2 People and setup modes): one card
   per source, labels and states only. The Tailscale card's body says "Reachable at
   <host>" from the direct link while `tailnet_direct.state` is `active`; it reports
   the gateway's own listener and never claims the viewer can reach it. Below, for
   the owner only (the invite read answered), "Invite…" and "Manage people in
   Tailscale" (`https://login.tailscale.com/admin/users`, a fixed URL, new tab,
   `noopener noreferrer`). Then the share link with "Copy Tailscale invite" for the
   owner and "Copy link" for a teammate. The AWS SSM card has "Make invite link".
2. "People · N" (`PeopleCrew.tsx`), N being the people rows listed. Under the
   heading, the line that one person can appear once per source, then one plain line
   each when Tailscale was not running at start (`daemon_not_found`) and when this Crew cannot
   report work per person (`usage_available` false and `usage_off` false); no tip icon. Each row:
   picture, name (with You), its source chip, the login and one activity (typing in a session from
   presence, else the running count, else here now or last seen), a green dot while
   connected (always on the viewer's own row), and ✎ when the row has a
   `tailscale_user_id`. A local operator row is the person who runs this Crew and
   carries this machine's own Tailscale user id (`access_set.owner_user_id`) once
   the daemon reported it, so everyone, the owner included, can rename themselves. Invites nobody accepted
   yet follow as rows of the same list with their source chip, their text faded and their buttons not, offering
   Resend (pending email invites) and Remove ("Revoke invite" on an SSM invite). Each row
   carries only its own tag, "Sent" or "Accepted, not connected yet". A link row dates itself "Created", an email invite "Sent". Remove on a link row says
   everyone who joined with the link loses access. N counts people, not those rows. A current member's invite is not a second row (matched by
   email, case-insensitively). To the owner, a person other than the owner and the
   viewer carries the one control of §2 (Remove, "Manage in Tailscale", or none); a
   person your organization manages reads "Managed by admin" for everyone; the confirm follows the row: "{name} loses access." on a connected person, "{name} loses access through this invite." on an unaccepted invite, "{name} can't connect." on an accepted share not connected yet, and the link sentence on a link; none promises anything about running work; when they came in under another address than the one invited, the
   row says "Invited as <email>, accepted with another account."
3. Advanced, collapsed, for the owner.

Each source card's invite button opens the one invite dialog on that source's pane
with its form; no other control on the page holds the form or makes an invite. Without a
connected Tailscale API key the dialog asks for the key first, beside the by-hand
share path. Links the owner holds (a reusable link, or a single-use link nobody has
used) are listed in the dialog, not in People. A sharing path adds its own pane to the
dialog and its own `transport` to its invite rows. A Crew that cannot say who people are has no People list, so the invite rows follow the sources (`PersonalWaiting`). The People page has no Assigned users section; the
capability code for it is unchanged. An accepted invite is not listed once its
person is a current member.

✎ opens a name-and-picture dialog. Any admitted person may change any person's
display name and picture, their own included (`routes_people`): equal rights
among the people a sharing path admitted by its own check
(`routes_identity._tailnet_person`: the direct listener after checking the access
set, or the SSM listener on a live invite), and the owner, which every teammate
passes as (§2 What a teammate may do). The People, sessions and mode reads, the Bots
roster and every Bot route admit a teammate the same way; a relay teammate's Bot
routes file their grant under the teammate's relay label (`members_access`). A
non-owner dashboard link session (a Telegram, Teams or Webex allowlist link) goes through `require_owner_for_dashboard_caller` and is refused,
as it is for the read. The record is keyed by stable Tailscale user id in the invite store's
`display` map, so it follows a renamed login and works for a person who was never
invited (the user id comes from the daemon's whois, `tailnet_live_allowlist`).
`decorate_people` attaches `tailscale_user_id` and lets a display record win over
the alias an invite carried. It is display only: no access path reads `display`,
the member record admission reads is untouched, and the verified login stays on the
row. Each change is audited as a `person_display` action and pushed as a
`shared_crew.people` frame. `GET /api/shared-crew/people` also carries `live`
(`{activity, session_key, session_title}`, the person's strongest activity across
sessions from `PresenceRegistry.live_by_principal`) for a person with a tab open.

The People surface (Settings > People) shows one setup empty state while no setup
path is `available` and no one but the viewer has been seen: it names the three paths, each with the availability its
capability reports and a link to existing docs only. It offers no button that does
nothing.

### Not in this build

Enterprise sign-in, per-person grants, revocation feeds, workload identity, Crew
registration and inference budgets are not part of this build; their seams are
described in the design doc. Every admitted person can use everything the Crew
can: there is no per-task authorization layer.

## 9. Records and migration

Every record carries `schema_version` (`codec.SCHEMA_VERSION`). It is the Shared Crew
record version, unrelated to the platform `CONTRACT_VERSION`. Rules:

- An added optional field keeps the version. A changed meaning bumps it, and the
  reader handles every older version.
- A reader preserves keys it does not own (`codec.split_extra` into `extra`, written
  back by `merge_extra`), so an older gateway's rewrite never drops a newer field.
  Session metadata also passes through `history.carry_unowned_metadata`.
- An enum value a newer writer added reads as the field's explicit fallback
  (`enum_or`), not as a refusal of the whole record.
- No migration rewrites history to add attribution. Legacy stays legacy.

The contracts are pinned by `test/test_shared_crew_contracts.py`. Changing a field
or an enum value changes that test in the same change.

### Operations

Prerequisites. One gateway on a host the operator controls. Collaborators reach it
through `tailscale serve` (preferred) or the tailnet address directly (only when
`KIROCREW_BIND` widens the bind), with
`dashboard.tailscale.trust_identity` on and `dashboard.tailscale.allowed_logins`
listing each person (section 2). Without that opt-in every remote caller is Unknown.
Per-person containment needs Linux with cgroup v2, a `systemd --user` session and the
memory and pids controllers delegated to the user manager; anything else runs with
admission counts only and reports it. Without the cpu controller the CPU limits alone are
not enforced, and the report says so.

Supported profiles.

| Profile | Admission | Containment | `hard_limits` |
|---|---|---|---|
| macOS, Windows, Linux without delegation | counts and queues | `unavailable` | refuses all work, by design |
| Linux, cgroup v2, delegated user manager | counts and queues | `best_effort` (CPU, memory, pids) | allowed |
| Unrestricted host root | counts and queues | `best_effort` | not adversarial containment |

Start, stop and configure. Start with `kirocrew gateway` (or the installed service)
and stop with `kirocrew stop`. Limits live under `dashboard.shared_crew` (section 4)
and are re-read within seconds, without a restart (every turn gate call refreshes
the gateway's service, so enabling admission applies to the next turn):

```bash
kirocrew config set dashboard.shared_crew.admission_enabled true
kirocrew config set dashboard.shared_crew.principal_concurrency 2
kirocrew config set dashboard.shared_crew.hard_limits true   # only on a delegated Linux host
```

Check what holds with `GET /api/shared-crew/capabilities` (what is enforced) and
`GET /api/shared-crew/capacity` (the effective limits, the containment report and the
viewer's usage). A `hard_limits` host that lacks a prerequisite logs
`hard-limit mode is on and containment is unavailable (<reason>)` at start and refuses
every admission and runtime start until it is fixed.

Migration. Nothing is rewritten. Sessions created before Shared Crew read as
`legacy_missing` (shown as the owner's, storage unchanged); their messages have no author. New sessions
and messages carry `attribution` and `author` stamps. No creator is backfilled and no
access is granted from an author: the one decision that reads an author is the edit
rule, which can only refuse (see Who may edit a message).

Rollback. Drain first: list `GET /api/shared-crew/work`, cancel what should not run
(`POST /api/shared-crew/work/{id}/cancel`), and wait until `capacity` shows nothing
active or queued. Then set `admission_enabled` false; new work passes through at once.
Accepted-work records stay in the task store (`tasks.db`), and attribution stays in
session metadata, which older readers carry as unowned keys. Never delete sessions to
roll back.

Diagnosing Unknown attribution. `GET /api/auth/me` answers the caller's `principal`.
`kind: unknown` with provenance `none` means the request did not come through a
verified tailnet path: check `trust_identity`, the caller's login in `allowed_logins`,
that `tailscale serve` (not Funnel or another proxy) fronts the port, and the gateway
log for whois failures. A channel sender is always Unknown in this build.

Quota ownership. `GET /api/shared-crew/capacity` names the limiting scope (`principal`
or `crew`) and the viewer's active and queued counts. `GET /api/shared-crew/people`
shows each observed person's usage when admission is on. Work records carry
`budget_key`, the opaque principal id charged.

Cancellation and recovery. Cancel a queued chat turn from its "Queued" line in the
chat, or any queued or admitted item by the cancel route with its `expected_revision`; a stale revision answers
409 with the current record. A restart reconciles accepted work before admitting new
work (section 4): nothing that may have run is replayed, and a chat turn queued across
a restart ends `cancelled` with its user row in the transcript to resend.

Cleanup. The admission service purges terminal work records that ended more than
24 hours ago (`IDEMPOTENCY_TTL_SECONDS`) from the task store at a process's first
admission and when a send is over the storage limit, while admission is on.
Presence, observed people and shared decisions are in memory and reset on restart.
Principal slices are runtime-only systemd units and disappear with the user session.

Known limits. Containment is `best_effort`: runtimes share the gateway's uid. IO is not
limited, and disk is accounting of accepted request bytes, not a filesystem quota. A
shared session's runtime stays in its first initiator's slice; with the runtime fabric on,
a person's CPU, memory and task ceilings do not reach turns on a shared engine, which
runs in the instance slice (Containment, above). Channel senders are
Unknown. The internal one-shot helpers and the CLI's own processes in the table in
section 1 bypass fair admission.
