---
title: "App peer calls: an app calls its own routes on another crew the same owner runs, over Remote Crew"
status: draft
author: subnetangel
created: 2026-11-20
last-audited: 2026-12-18
audited-at: 7fda60e4a8
doc-pr: 55424
implementation-prs: []     # filled when the implementation PR opens
tracking-issues: [40040]
supersedes: []
superseded-by: []
---

# RFC: App Peer Calls

> **Status:** `draft`. Nothing in this document is built on main, and this PR changes
> no code. Acceptance is requested from a maintainer. The baseline was verified at
> `7fda60e4a8`: no App Kit seam lets an app reach another crew. `AppContext`
> (`src/kiro_crew/apps/context.py`) has no peer member, `Permissions`
> (`src/kiro_crew/apps/manifest_sections.py`) has no peer key, and a grep of
> `src/` for `request["peer"]`, `ctx.peers` and `permissions.peers` finds nothing.

## Summary

An app installed on two crews of the same owner, where one crew (the hub) reaches the
other through Remote Crew, calls its own `/api/apps/<app>/peer/<subpath>` routes on the
other crew, and nothing else there. The call rides the tunnel Remote Crew already holds
and a token the far crew's own `generate_token` mints, so no listener opens and no new
kind of secret exists. The far crew learns who is calling from a claim in that token,
never from the request.

```
hub: app ─▶ ctx.peers.request(instance, "POST", "rpc/bob", json=…) ─┐
                                                                      ▼
      tunnel manager: peer token for (instance, app), minted over the
      instance's SSH or SSM channel with `kirocrew token --app --peer`
                                                                      ▼
      X-Crew-App-Peer: <token>  ──▶ existing forward ──▶ far crew loopback
                                                                      ▼
far crew: token middleware ─▶ only /api/apps/<app>/peer/* ─▶ request["peer"]
          = {"gateway_id": <hub>, "app": <app>}, no user ─▶ the app's route
```

The first user is an agent-to-agent app: a Bot on the owner's laptop asks a Bot on the
owner's development machine, and the answer comes back from that Bot's own thread.

## Motivation

### Current state

Verified at `7fda60e4a8`.

- **The tunnel and its token.** "The hub tunnels to the remote's loopback port over SSH
  or AWS Systems Manager, mints a short-lived dashboard token on the remote"
  (`src/kiro_crew/docs/remote-crew.md`, the opening section). The mint runs `kirocrew token --ttl 20h
  --port <remote port>` there (`_token_subcommand` in `instances/token_mint.py`, called through
  `_mint_for` in `instances/ssh_tunnel_manager_transport.py`). The route it calls
  mints a full owner token: `generate_token(owner_id or "local-app", ...)`
  (`api_token_local` in `dashboard/handlers/core_local_token.py`).
- **What the hub forwards.** The hub's Remote Crew route forwards only `api/chat` and
  `api/stream` (`_PROXY_ALLOWED_PREFIXES` in `dashboard/handlers_instances_peer.py`),
  and only for the owner (`"remote-crew proxy is owner-only"`, same file).
  `is_host_owner_dashboard_request` is false for any request whose `app` claim is not
  empty (`is_host_owner_dashboard_request` in `dashboard/handlers/source_providers.py`).
- **Apps cannot mint.** `/api/token/local` refuses an app backend: "An app backend
  cannot request an owner token." (`api_token_local`).
- **No app surface.** No permission, SDK member or request key names another crew
  (see the status note above).
- **Remote dispatch is something else.** `work_ledger.remote_dispatch` "Lets a conductor
  on another machine place work items on this crew" (`docs/configuration.md`). It
  opens a fresh worker for the owner's conductor chat. It never reaches a Bot's own
  thread, and an app cannot call it.
- **A precedent for a scoped token.** The connected-computer credential is minted on the
  far gateway over SSH with `generate_token`, carries its own `aud`, and is refused by
  every dashboard sink (`mint` in `connected_computers/connector_token.py`;
  `CONNECTOR_AUDIENCE` and `validate_token` in `dashboard/token_auth_tokens.py`). This RFC follows that shape.

### Problems

1. An app that serves the same owner on two machines has no supported way to talk to
   its other copy. The only reach that exists is the owner's own.
2. Handing an app the owner's Remote Crew token would give it everything the owner has
   on the far crew, which is more than any app needs.
3. An app that invents its own token or listener for this is home-made authentication
   with nobody maintaining it.

## Goals

- An app on the hub calls `/api/apps/<the same app>/peer/<subpath>` on a Remote Crew
  instance of the same owner, and nothing else there.
- The owner of the far crew opts in per app. The hub's owner consents to the capability
  at the app's trust prompt.
- The far app learns the calling hub's identity from the token, never from the body.
- No new listener, no new secret type, and no bearer token an app holds.
- Every refusal fails closed and is audited on the side that refused.

## Non-goals

- Crews of two different owners. That needs a different trust root and a separate
  review.
- Any other reach on the far crew: chat, the control plane, other apps, or token routes.
- A chained crew (reached through another crew's hop) or a headless crew. Both are
  refused in the first version.
- Apps whose routes run in a separate backend process. The claim reaches in-gateway
  route handlers first; forwarding it to a backend process is a later step.

## Design

### 1. Manifest: `permissions.peers`

`permissions.peers: true`, parsed with `is True` like the other flags. It is the one
entry (`ownRoutes`) of a staged grant family `peers`, registered explicit-only in
`apps/point_grants.py` (`register_permission_grants`): an install approves what
the trust prompt showed, an update that adds it waits for the owner on the app's page,
and a stored set written before the family existed approves nothing in it. A reader,
`app_holds_peers(app)`, checks the live manifest, the approved set, `enabled` and the
execution ceiling on every use. The trust prompt says: "This app also asks to call
itself on your other crews". Without the grant, `ctx.peers` is `None`.

Both ends must declare it: the hub to make calls, the far crew to take them.

### 2. "Apps may reach this crew"

A per-app switch on the far crew, because that owner decides what reaches it. Off by
default. It is stored where only the gateway writes, beside the approved grants
(`member-records/app-peer-reach/<app>.json` through `apps/protected_app_state.py`), as
`{"on": bool, "gen": int}`. Every change bumps `gen`, and the token carries the `gen`
it was minted under, so turning the switch off refuses every token minted before, even
after it is turned on again. An unreadable record reads as off. An uninstall removes it.

It is set on the app's page, next to the peers permission, through `GET`/`PUT
/api/apps/{name}/peer-reach`. Only the host owner may read or set it: a Shared Crew
teammate passes the dashboard owner gate but does not decide what reaches the owner's
crew, and an app token or the internal secret is refused. `peer-reach` joins
`CORE_APP_ROUTE_SEGMENTS`; `peer` does not, because the peer routes are the app's own.

### 3. The mint

The hub runs, on the far crew, over the channel it already uses for its own token:

```
kirocrew token --app <app> --peer <hub gateway id> --ttl 1h --port <remote port>
```

The CLI checks both names before they reach a URL and asks
`/api/token/local?app_peer=<app>&peer=<hub>`. That route has already verified the local
secret, the transport and the owner's process, and refused an app backend. The new
branch then refuses unless the names are well formed, the hub is not this gateway
itself, the app holds `permissions.peers` here, and the switch is on. It calls the
existing `generate_token` with:

| Claim | Value |
|---|---|
| `sub` | `app-peer:<hub gateway id>` |
| `aud` | `kirocrew-app-peer` |
| `peer_app` | the app |
| `peer_gw` | the hub's gateway id (`gateway_identity.gateway_id()`, a random 32-hex id) |
| `pgen` | the switch generation |
| `session_exp` | at most one hour |

No link nonce is registered. The CLI prints `app-peer-token=<token>` instead of a URL,
and the hub's mint parses that line. SEL: `token.local` with `app-peer-token-issued
app=<app> peer=<hub>`, or `app-peer-refused code=<code>`.

`validate_token` refuses `aud=kirocrew-app-peer` exactly as it refuses a connector
credential, so a peer token is never a dashboard link, a session, an app token or a
logout subject, whatever route it is presented to.

### 4. Admission on the far crew

A request that carries an `X-Crew-App-Peer` header is decided first in the token
middleware and in full: it is admitted or refused there and never falls through to a
cookie, the internal secret or any other credential. Admission checks, in order: shape
and length, signature, audience, `session_exp`, the dashboard's revocation generation,
the claims, `app_holds_peers`, the switch and its generation. Then the path:

- only `/api/apps/<the token's app>/peer/<segment>[/<segment>...]`, at most 16 segments;
- no `%`, no backslash, no empty segment, no segment that starts with a dot;
- the decoded path the router sees equals the raw path.

Anything else is refused rather than normalized, so no spelling can route somewhere the
check did not see. An admitted request carries `request["peer"] = {"gateway_id":
<hub>, "app": <app>}` and no user: `request["user"]`, `request["app"]` and
`request["auth_token"]` are empty and `is_dashboard_user` is false, so every owner gate
and every app-token check refuses it. Refusals are 403 with a code:

| Case | `code` |
|---|---|
| Expired, revoked, stale generation, not a peer token | `app_peer_token_refused` |
| App not holding the grant here, switch off | `app_peer_not_allowed` |
| Not the token's app's peer route, or not plainly spelled | `app_peer_path_refused` |

SEL: `app_peer_auth` per request, granted or denied, with the hub id and code.

### 5. The hub: `ctx.peers`

Present only when the manifest declares the permission.

```python
peers = ctx.peers
crews = peers.instances()        # [{"id", "name", "connected"}]
res = await peers.request(crews[0]["id"], "POST", "rpc/bob", json={...})
res["status"], res["body"]      # int, parsed JSON or None
peers.gateway_id                 # this gateway's id
```

- `request(instance_id, method, subpath, *, json=None, params=None, timeout=None)`
  re-checks the grant, vets the method (GET, POST, PUT, PATCH, DELETE), the subpath
  (the segment rule above), small string params and a 1 MiB body, and builds
  `api/apps/<this app>/peer/<subpath>` itself, so an app cannot name another prefix.
- The tunnel manager gets one new carrier for it. It mints the peer token over the
  instance's SSH or SSM channel with the same mint seam the owner token uses, keeps it
  per instance and app for its hour (the app never sees it), and sends the request on
  the already-open forward with the token in `X-Crew-App-Peer`, the far crew's own
  loopback `Origin` as the other carriers send it, no cookie and no redirects. The reply
  is bounded at 8 MiB. On `app_peer_token_refused` it mints once more and retries once.
  A chained, headless or fargate crew is refused (`app_peer_unsupported`). A disconnect
  forgets the tokens.
- The reply's JSON strings pass the redactor the other Remote Crew readers use.
- SEL `apps.peer.<app>` per call: instance, method, subpath, status and bytes.

### 6. Logs and audit

| Where | Row |
|---|---|
| Far crew, each mint | `token.local` (`app-peer-token-issued app= peer=` or `app-peer-refused code=`) |
| Far crew, each request | `app_peer_auth` (granted or denied, code, hub id) |
| Far crew, each switch change | `peer_reach` (`reach=on|off gen=<n>`) |
| Hub, each call | `apps.peer.<app>` (instance, method, subpath, status, bytes, or the error code) |

No row carries a token or a body.

## Migration plan

One implementation PR, because each piece is inert without the others: a permission
nobody can use, a switch nothing reads, a token nothing admits.

**Phase 1 (implementation PR).** Items 1-5 above, their docs (`docs/app-kit/`
manifest and API references, `app-kit-platform` §48, `cli`, `instances`) and tests.
App Kit seam level 13.

Exit criteria:

- A peer token is refused by `validate_token` on the link and session paths, and by the
  middleware on every path but its app's `/peer/*` routes, encoded spellings included.
- The mint refuses without the grant, with the switch off, for an unknown app, a
  malformed id and the crew's own id.
- Turning the switch off refuses older tokens, and turning it back on does not revive
  them.
- `request["peer"]` comes only from the token: a forged `peer` in the body is ignored,
  and an owner session on a peer route carries no claim.
- An admitted peer request passes no owner gate.
- With two crews from the branch, an app on one asks its copy on the other and gets an
  answer, and every refusal above is seen end to end.

**Phase 2 (later, separate RFC or PR).** Claims for apps whose routes run in a separate
backend process; SSM-specific checks if review finds any; a hub list on the switch
(open question 2).

## Backward compatibility

Compatible. Nothing that works today changes:

- `kirocrew token` without `--app` behaves as before; an older far crew that does not
  know `--app` fails the mint, which the hub reports as `app_peer_mint_failed`.
- `/api/token/local` without `app_peer` or `peer` mints exactly as before.
- A manifest without `permissions.peers` gets no `ctx.peers`. A manifest that already
  declares it (a host that ignored the key let it through) has a stored set that lacks
  the explicit-only family, so it waits for the owner's approval.
- `validate_token` refuses one more audience that no token carried before.
- The token middleware takes the new branch only for a request with the new header.

## Security considerations

- **Exposure.** No new port, bind or route outside the app's own namespace. Both ends
  stay on loopback, as Remote Crew does today.
- **Credentials.** The peer token is the far gateway's own `generate_token` token with a
  narrow audience and at most an hour of life, minted by the far gateway over a channel
  the owner already authorized (their SSH key or their AWS credentials). It is held by
  the hub's tunnel manager and never handed to app code, and it travels in a header,
  never a query string or a cookie, so it stays out of access logs.
- **Blast radius of a compromised hub app.** It can reach only its own `/peer/*` routes,
  on crews whose owner turned on the switch for it. It cannot reach chat, other apps,
  the control plane or the token routes there.
- **Blast radius on the far crew.** The token carries no user and passes no owner gate,
  so it cannot change settings, install apps or mint tokens. The far app's own policy
  decides what a hub may do; the core only says which hub is calling.
- **An owner token gains nothing.** The owner's session on a peer route carries no peer
  claim, and an owner token presented in the peer header is refused.
- **Same-owner assumption.** Remote Crew already gives the hub's owner full access to
  the far crew. This gives an app less than that. It must not be reused across owners.
- **Hub identity.** `peer_gw` is what the hub said when it minted over the owner's own
  channel. On a same-owner pair that is the owner speaking; it is not proof against a
  different owner, which is a non-goal.

## Alternatives considered

### Give the app the owner's Remote Crew token

Rejected: it reaches everything the owner reaches on the far crew.

### Widen the hub's Remote Crew route to `api/apps/*` for apps

Rejected: that route carries the owner's credential, so the far crew could not tell the
app from the owner or scope the call to one app.

### An app-held secret or its own listener

Rejected: home-made authentication, a new secret format, and a new thing to expose.

### Remote dispatch

Rejected for this use: it opens a fresh worker for the owner's conductor chat and does
not reach an app or a Bot's own thread.

### Read the hub's identity from the request body

Rejected: anything the hub's app writes is a claim, not identity. Only the token's claim
is trusted.

## Open questions

1. Is an empty `request["user"]` the right way to keep a peer request out of owner
   gates, or should the middleware set a distinct principal such as `peer:<gateway id>`?
2. Should the switch also list which hub gateway ids may mint, or is "the owner's own
   Remote Crew hub" enough on the same owner?
3. The gateway id is stable per data home and changes on a fresh install. Should the
   switch's page show the ids that minted recently, so an owner can see a new one?
4. SSM-connected crews use the same mint seam. Does review want SSM to ship at the same
   time as SSH, or behind a follow-up?
