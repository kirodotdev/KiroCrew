---
title: Remote Crew pane relay — open a remote crew's pane through the hub's own origin
status: partial
author: RohanK6
created: 2026-12-01
last-audited: 2026-12-09
audited-at: e1b0d43fad
doc-pr: null
implementation-prs: [46231]
tracking-issues: [28937]
supersedes: []
superseded-by: []
---

# RFC: Remote Crew pane relay — open a remote crew's pane through the hub's own origin

**Status:** partial. On main (e1b0d43fad) a relay is built and ships dark behind
`instances.pane_relay` (default `false`): the capability store and owner-only mint
(`dashboard/instance_pane_relay.py`), the HTTP and WebSocket relay under
`/instance-pane/<capability>/` (`dashboard/instance_pane_relay_route.py`), the route
classification (`dashboard/instance_pane_route_class.py`), a server-side rewrite of
the remote's shell so the pane boots under the prefix
(`dashboard/instance_pane_shell_rewrite.py`) where Phases 2a-2c proposed SPA changes, and the
parent's mint and renew in `InstancesViewport.tsx`. Not built: the MessagePort
channel (Phase 3; the pane still talks over `postMessage`) and the `auto` default
(Phase 4). The text below is the design as proposed. It was the
request for change that maintainer iamwhatever asked for when closing
[#15720](https://github.com/kirodotdev/KiroCrew/pull/15720) ("an RFC for the
same-origin relay (capability format, auth, what the remote pane can reach),
followed by smaller PRs"), and that bolichen97 pointed to on
[#28937](https://github.com/kirodotdev/KiroCrew/issues/28937). The relay shipped as one PR, not as the
phases below. Every main-side reference below was read at `82c1f47f32`.

**The decision asked for:** accept the design in §1–§6 and Phase 1a (a relay that
ships dark and default-off). Each later phase still goes through its own review.

Credit: the need is neilieva's #28937, jcjaskula-aws's
[#15475](https://github.com/kirodotdev/KiroCrew/issues/15475) (the four ways the
pane fails on a non-loopback origin) and joshwegener's Tailscale Serve report on
#15720. The relay shape is vinayshah1998's #15720. This document keeps its
direction and splits it into reviewable parts.

## Summary

A hub dashboard reached over an HTTPS tunnel or Tailscale Serve cannot open any
Remote Crew pane. The pane is an iframe at `http://<page host>:<forward port>`, a
port only the hub's loopback has. This RFC serves the pane under a path on the hub's
own origin instead: `/instance-pane/<capability>/...`. The hub forwards each
request over the SSH or SSM forward it already holds.

Serving a remote dashboard on the hub's origin is safe only if the pane stays a
stranger to the hub. So the relay is built on three rules:

1. The pane always runs in an **opaque origin**. The iframe's `sandbox` attribute
   and the relay's own `CSP: sandbox` response header both enforce it.
2. The browser holds only a **short-lived, pane-scoped capability**. On the relay
   path the remote crew's dashboard token never reaches the browser.
3. The relay forwards to **one place only**, that instance's forward. It never
   reaches the hub's own routes, cookies or storage.

## Motivation

### Current state (verified at `82c1f47f32`)

- **The pane URL.** `InstancesViewport` builds the pane `src` as
  `` `http://${window.location.hostname}:${w.port}/?token=...` ``
  (`srcFor` in `website/src/components/InstancesViewport.tsx`). `w.port` is the
  hub's local forward port, handed out from `instances.tunnel_base_port` (default
  `7778`, `src/kiro_crew/docs/remote-crew.md:645`).
- **The remote token reaches the browser.** The hub mints a dashboard token on the
  remote (`remote-crew.md:11`) and returns it to the page:
  `api.refreshInstanceToken` answers with `token`, which `paneCredentialFor` puts
  into the warm-pane state that `srcFor` reads.
- **The frame policy.** The hub's CSP is
  `frame-src 'self' blob: https://*.cloudfront.net{frame_src_extra}` (the
  `_BASE_CSP` template in `src/kiro_crew/dashboard/server.py`, "applied to all
  dashboard responses"). The extra sources are loopback hosts on any port
  (`_LOOPBACK_FRAME_SRC`), app frame sources, and, with instances on,
  `http://*.localhost:*` (`_INSTANCES_FRAME_SRC_EXTRA`).
- **The honest error.** Since #15866 (merged 2026-10-03),
  `isEmbeddableLoopbackOrigin` in `website/src/lib/tunnelOrigin.ts` decides
  before mounting whether the page's origin can frame the pane (the
  `nonLoopbackOrigin` check in `InstancesViewport`). On a non-loopback origin no
  iframe is mounted, and a card explains why. #31018 made that card print one
  `ssh -L` line for every pane port.
- **Pane identity.** The parent tells panes apart by the sender's origin:
  `resolveTunnelOrigin(e.origin, portToId)`, defined in `tunnelOrigin.ts` and
  called from `InstancesViewport`. Each pane has its own port, so its own origin.
  On the pane side, `isEmbeddableHubOrigin` refuses a parent that is not on a
  loopback origin.
- **How a request proves who it is.** The remote gateway reads a `?token=` query,
  the `mc_token_<port>` cookie, or a Crew API bearer (the `query_token`,
  `cookie_token` and `bearer_token` reads in
  `src/kiro_crew/dashboard/token_auth.py`). The cookie is set `SameSite=Lax` in
  the same file. `check_origin` in `src/kiro_crew/dashboard/origin.py` refuses
  `Origin: null` as an opaque origin, and the WebSocket check follows it.
- **Build base.** Vite's `base` comes from `resolveBuildBase(KIROCREW_BASE_PATH)`
  in `website/vite.config.ts`. It is fixed when the bundle is built, not per page
  load.
- **Prior art for a token the page never sees.** The desktop relay viewer adds a
  Crew's access token in a `Kiro-Relay-Authorization` header from the main
  process, and the page gets no preload script, so its JavaScript cannot read the
  token (`remote-crew.md:417-420`).

### Problems

1. **No pane off loopback.** A phone over a tunnel, a laptop over Tailscale Serve,
   or a browser behind a reverse proxy gets the #15866 card for every crew. The
   only fixes today are publishing every forward port too, or opening the hub on
   its own localhost.
2. **Same-origin is stronger than same-site.** The direct pane is cross-origin but
   same-site with the hub, and the code relies on that for its `SameSite=Lax`
   cookie (the comment above the `src` line in `srcFor`). A relay under the hub's
   origin and path would be same-*origin*. A naive relay would hand the remote
   dashboard the hub's DOM, cookies, Web Storage and owner APIs.
3. **#15720 was one 13,300-line change** across 193 files, mixing the backend
   relay, a frontend relocation sweep and the pane switch. It could not be
   reviewed in one piece.

## Goals

- From a non-loopback HTTPS origin, picking a remote crew opens its full pane,
  over the one port the tunnel already publishes.
- The relayed pane has no more reach into the hub than a direct pane has today.
  Ideally it has less.
- On the relay path, the remote crew's dashboard token never reaches the browser.
- A hub opened on loopback keeps today's direct pane, unchanged.
- Each phase ships, and can be dropped, on its own.

## Non-goals

- Sibling hosts (`<crew>.<published host>`). Crew Tunnel and Tailscale Serve
  publish one exact host, with no wildcard DNS or TLS.
- Publishing each forward port through the tunnel.
- Native chat with a remote crew without an iframe (#6180). That is a separate,
  smaller surface, and this RFC neither needs nor blocks it.
- Panes over a transport with no pane today (Fargate crews,
  `remote-crew.md:69`).
- App web origins inside a relayed pane (`remote-crew.md:155-159`). Such apps keep
  working on a loopback hub only, until a future RFC settles them.
- Microphone, fullscreen and display capture in a relayed pane. Permission
  delegation through the iframe's `allow` attribute targets the frame's origin,
  and an opaque origin likely gets none of them. A direct pane keeps them.
- Any change to how the hub mints remote tokens, or to the tunnel itself.

## Design

### 1. When the relay is used

The parent picks per pane at mount time:

| Page origin | Remote supports relay | Setting | Pane path |
|---|---|---|---|
| loopback (today's `isEmbeddableLoopbackOrigin` set) | any | any | direct, unchanged |
| non-loopback | yes | `instances.pane_relay` on | relay |
| non-loopback | no | any | today's #15866 card, plus "update the remote" |
| non-loopback | any | off | today's #15866 card |

"Remote supports relay" is a field the remote advertises in the status answer the
hub already reads, `pane_relay: 1`. It ships with the phase that makes the SPA
relay-capable (Phase 2b), and the hub never relays to a remote that does not
advertise it. `instances.pane_relay` is a new setting, default **off** from Phase
1 until Phase 4 flips it to `auto`. Off means no capability is minted and the relay
route answers `404`.

### 2. The capability

`POST /api/instances/{id}/pane-relay` mints one. It is owner-only and refused
unless that instance's forward is up.

- **Format:** 32 random bytes from `secrets.token_urlsafe`, held only in the hub's
  memory, never on disk. It names an entry `{instance_id, forward_generation,
  pane_slot, peer, expires_at, hard_expires_at}`.
- **Lifetime:** 15 minutes, renewed by the parent while the pane is open, with a
  hard cap of 1 hour from the mint; after that the parent mints a new one and
  reloads the pane. It dies at once when the pane closes, the instance
  disconnects, the forward is rebuilt (a new `forward_generation`), the owner signs
  out, or the gateway restarts.
- **Binding:** one instance, one pane slot, one forward generation, and the peer
  that minted it. The relay applies the same peer pinning (`bind_token_peer`,
  `_peer_key_for_request`) and `allowed_logins` check a hub session gets, because
  a capability request carries no hub credential that would trigger them. The pin
  is only as narrow as the peer the hub can resolve. With a tailnet peer resolved
  (Tailscale Serve plus `trust_identity` and `allowed_logins`),
  `resolve_forwarded_peer` gives each login and node and the pin does separate
  clients. Without one, `_peer_key_for_request`
  (`src/kiro_crew/dashboard/token_auth.py`) falls back to `ip:<request.remote>`,
  and on the entry port to `ip:127.0.0.1`, so behind a same-host tunnel or
  reverse proxy, which is exactly the #28937 setup, every client on loopback
  shares one pin. The pin then only rejects a client that is not on loopback, not
  one more process or tab behind the same proxy. For that case the binding falls
  back to the instance, pane slot and forward generation plus the lifetime cap,
  and open question 2's one-time ticket is the stronger answer.
- **Comparison:** constant-time lookup by a hash of the capability. An unknown,
  expired, revoked, other-instance or other-peer capability gets a plain `404`,
  with no body that says why.

The capability is a bearer secret in a URL. It is never written to an access log,
an audit line or an error. Every relay response sends `Referrer-Policy:
no-referrer`. The remote's own HTML could still lower that with a `<meta
name=referrer>`, and the path is visible to the tunnel's edge like every other URL
on it, which is why the lifetime, the cap and the peer binding carry the weight,
not the secrecy of the URL alone (open question 2).

### 3. Auth to the remote, and the request side

On the relay path the browser never gets the remote token. The hub, as the client
of its own forward, holds the remote session for the pane:

- On mint, the hub signs in to the remote over the forward with the token it
  already mints (the `?token=` exchange), and keeps the resulting cookies in a
  per-pane server-side jar. The jar takes the remote's later `Set-Cookie` answers
  too, so session rotation (`mc_token_<port>`, `mc_refresh_<port>` on
  `/api/auth`) and expiry keep working. The hub API stops returning the remote
  token to the page for a relayed pane.
- Request headers are an **allowlist** too: method, the path tail, `Accept*`,
  `Content-Type`, `Content-Length`, `Range`, `If-*` and the WebSocket handshake
  headers. Everything else is dropped, including `Cookie`, `Authorization`,
  `X-Internal-Secret`, `Forwarded`, `X-Forwarded-*`, `X-Real-IP` and
  `Tailscale-*`, which the remote's own forwarded-peer reading would otherwise
  trust.
- The path tail is normalized. A tail with `..`, or `%2e` or `%2f` in any case, is
  refused with `400`.
- The hub sets `Host` to the forward's loopback address. It sets `Origin` to the
  forward's own origin only when the browser's `Origin` is `null` (the sandboxed
  pane) or absent. Any other `Origin` is refused with `403`. The hub becomes the
  remote's CSRF boundary: a request reaches the remote only with a live capability
  from the opaque pane.
- `OPTIONS` preflights for the pane's own requests are answered by the relay, not
  forwarded.

### 4. What the relayed pane can reach

| Destination | Reachable from the pane? | Enforced by |
|---|---|---|
| that instance's forward, under the capability prefix | yes | the relay route |
| another instance's forward | no | capability binding |
| the hub's own `/api`, `/ws` and pages | no | opaque origin (no hub cookies), the pane CSP's path-scoped `connect-src` and `form-action` |
| the hub's cookies, Web Storage, IndexedDB, DOM | no | opaque origin |
| the parent window | only the MessagePort the parent hands it | §6.4 |
| a top-level tab on the relay URL | loads, still opaque | `CSP: sandbox` on the response |
| a popup the pane opens | still sandboxed | `allow-popups` without `allow-popups-to-escape-sandbox` |
| the pane navigating itself out of its prefix | loads opaque, with no hub session | the iframe's `sandbox` attribute; no hub cookie is sent from an opaque cross-site frame |

Rules for the relay route itself:

- It forwards only to `127.0.0.1:<forward port>` of the capability's instance. It
  never takes a host, port or scheme from the request.
- HTTP and WebSocket. It does not follow redirects. A `Location` pointing at the
  remote's own origin, or a root-relative `Location: /x`, is rewritten into the
  capability prefix. Any other `Location` becomes a `502`.
- Response headers are an **allowlist**: content type, length, encoding, cache
  and range headers, `ETag`, `Last-Modified`, `Content-Disposition`, and the
  WebSocket handshake headers. Everything else is dropped. That includes
  `Set-Cookie`, which would otherwise write into the hub's cookie jar (cookies are
  per host, not per port or path); `Clear-Site-Data`, which would wipe the hub's
  own storage; `Refresh`; `Link`; the remote's own CSP; and
  `Service-Worker-Allowed`.
- Every response gets `X-Content-Type-Options: nosniff`, `Referrer-Policy:
  no-referrer` and the pane CSP below. HTML and API answers get `Cache-Control:
  no-store`; hashed static assets keep their cache headers.
- The pane is an opaque origin, so its own module scripts, fonts and `fetch` calls
  are cross-origin requests with `Origin: null`. The relay answers them with
  `Access-Control-Allow-Origin: *` and no credentials, and with
  `Cross-Origin-Resource-Policy: cross-origin`. That is safe because the response
  carries no hub credential, and reaching it at all takes the capability in the
  path.
- Body size, request rate and open WebSockets per capability have bounds, so a
  leaked capability is not a free proxy.

### 5. The CSP and frame policy

**The hub page's `frame-src` needs no new source.** The relay URL is on the hub's
own origin, which `'self'` in the hub's `frame-src` already admits. The loopback
list (`_LOOPBACK_FRAME_SRC`) and the instances-only `*.localhost` source
(`_INSTANCES_FRAME_SRC_EXTRA`) stay as they are for direct panes. No source is
widened.

**Every relay response carries its own policy**, so the browser enforces it
whatever the iframe attributes say. It is `_BASE_CSP` with three changes, so the
real SPA keeps everything it uses today (its inline scripts, fonts, workers, media
and app frames):

1. a `sandbox allow-scripts allow-forms allow-popups allow-modals
   allow-downloads` directive, with no `allow-same-origin`;
2. `connect-src` and `form-action` scoped to
   `https://<hub host>/instance-pane/<capability>/` (and its `wss:` twin), in place
   of the hub's own sources;
3. `frame-ancestors`: the OUTER relay response (the document the hub frames)
   carries `frame-ancestors 'self'`, so no other site can frame a relay URL. A
   response the pane itself nests (a widget or MCP-app frame) carries NO
   `frame-ancestors`, for the opaque-ancestor reason in §6 item 6.

- `sandbox` without `allow-same-origin` makes the document opaque even when it is
  opened outside the iframe. Without the header, a remote page that navigates its
  top window to its own relay URL would run same-origin with the hub. The iframe
  also gets the same `sandbox` attribute, as a second layer.
- CSP ignores the path after a redirect, so the relay never redirects out of the
  prefix (§4).
- The relay route is the one place `_BASE_CSP` is not sent as is. Phase 1a pins
  that the two policies do not both reach a relay response.

### 6. The pane SPA under a prefix and in an opaque origin

Six things in the dashboard SPA assume it sits at `/` on its own origin. Items 3
to 6 follow from the opaque origin, not from the SPA's own code; items 5 and 6
rest on the HTML and CSP specifications and no browser was run to confirm them,
so a real-browser check is a Phase 2a exit criterion:

1. **Asset URLs.** The built `index.html` loads `/assets/...`. Under the relay
   prefix that resolves to the hub's own `/assets`. The pane build has to use a
   relative base (`./`), so `index.html`, dynamic `import()`, `modulepreload` links
   and CSS `url()` all resolve inside the prefix. The relay does not rewrite HTML.
2. **API and WebSocket URLs.** `fetch('/api/...')` from a page at
   `/instance-pane/<cap>/` also resolves to the hub's `/api`, and `<base href>`
   does not change absolute paths. The SPA needs one runtime base, read from the
   URL it was loaded at, that every API client, WebSocket, router, worker and media
   URL goes through. A build check fails on a gateway URL that bypasses it.
3. **Storage.** An opaque origin has no cookies, `localStorage` or IndexedDB, and
   access throws. The SPA's storage use needs an in-memory fallback in relay mode.
   Drafts and view state the pane keeps today then last only as long as the pane
   (open question 4).
4. **Talking to the parent.** `event.origin` is `"null"` for every relayed pane,
   so `resolveTunnelOrigin` cannot tell them apart, and `isEmbeddableHubOrigin`
   refuses the parent. Instead the **pane** starts a handshake on each load. The
   parent answers only when `event.source` is the iframe it mounted for that pane,
   and hands it one `MessagePort`, posted with target origin `*` because an opaque
   origin cannot be named. Everything sent over the port is treated as readable by
   a hostile pane, and nothing the hub would not show a direct pane goes over it.
   A document that replaces itself in the frame does a fresh handshake and gets a
   fresh port. The old one is closed.
5. **Workers.** An opaque-origin document cannot load a Web Worker or module
   worker from an `http(s)` URL: a worker script is fetched same-origin, an
   opaque origin matches no `http(s)` origin, so
   `new Worker('https://<hub>/instance-pane/<cap>/w.js')` fails (Chromium throws
   `SecurityError` at construction; the spec fires the worker's `error` event).
   `data:` is not an escape, because the base policy's `worker-src 'self' blob:`
   (`server.py`) does not admit it. Today the SPA builds every worker from a URL,
   not a blob (`new Worker(workerUrlWithBuildKey(...))` in
   `website/src/pierre/PierreImpl.tsx`, `diffOffThread.ts`,
   `website/src/linkPreview/textPatterns.ts`,
   `website/src/utils/highlightClient.ts`), so this IS new runtime code: in relay
   mode those four sites fetch the worker bytes and wrap them in a `blob:` URL.
   A blob module worker has no base for relative `import`s, so its chunks load
   from absolute prefix URLs (CORS requests the relay's `null`/`*` answer covers),
   and it inherits the pane CSP, which keeps `wasm-unsafe-eval` for the Pierre
   worker.
6. **`frame-ancestors` and an opaque parent (to verify in a browser).** A nested
   frame the pane itself draws (a widget or MCP-app frame) sits in a chain whose
   middle ancestor is the opaque pane document. `frame-ancestors` is matched
   against EVERY ancestor (`frame_ancestors_value`, `src/kiro_crew/dashboard/origin.py`),
   and no source expression (`'self'`, a named host, or `*`) matches an opaque
   origin, so any `frame-ancestors` on the nested frame's response would refuse
   it. The remedy is to send NO `frame-ancestors` header on a nested relay
   response and rely on the capability; a widget built from `srcdoc` or `blob:`
   gets no HTTP `frame-ancestors` check at all. The OUTER relay response the hub
   frames keeps `frame-ancestors 'self'`: there `'self'` is resolved against the
   response URL's own origin, not the sandboxed document, so it holds.

Until the remote advertises `pane_relay: 1`, none of this is active, and the SPA at
`/` behaves exactly as today.

## Migration plan

Each phase is one PR. The parent never picks the relay until Phase 4, so any phase
can stop without leaving a half feature. Dependencies: 1a → 1b; 2a → 2b → 2c; 3
needs nothing before it; 4 needs 1b, 2c and 3.

| Phase | Scope | Exit criteria |
|---|---|---|
| **1a. Relay core, dark** | `dashboard/instance_pane_relay.py`: the mint route, the capability store, the HTTP relay, both header allowlists, CORS and CORP answers, the pane CSP, log redaction. The `instances.pane_relay` setting, default off, with its row in the `remote-crew.md` settings table and the instances specs. `route_access` labels (tier `unstable`) for the mint route and the relay route, and an exact-prefix exemption in the hub's auth middleware for the relay route only. | With the setting off, the relay route answers `404` and nothing is minted. With it on: a minted capability relays `GET /` to a fake forward. An unknown, expired, hard-expired, revoked, other-instance or other-peer capability gets `404`. `Set-Cookie`, `Clear-Site-Data` and a remote CSP never reach the browser. A root-relative `Location` stays in the prefix; a foreign one becomes `502`. A browser `Cookie`, `Authorization` or `X-Forwarded-For` never reaches the remote. A `..` or `%2f` tail gets `400`. An `Origin` other than `null` or absent gets `403`. The capability never appears in a log line. Only the pane CSP, not `_BASE_CSP`, reaches a relay response. A mint by a non-owner is refused, and a mint while the instance's forward is down is refused. The exemption is for the exact `/instance-pane/` prefix (trailing slash included), so `/instance-pane`, `/instance-pane-x` and `/instance-panex` still go through hub auth and get its `401`; within the exempt prefix, every capability that does not validate gets the same plain `404`, so the status is never an oracle for whether a capability is valid. A test confirms the remote accepts the relayed session on pages, `/api` and static files (open question 1). |
| **1b. WebSockets and bounds** | The WebSocket relay; size, rate and connection bounds. | A WebSocket opens through a capability and closes when it is revoked. Bounds refuse with `429` past their limit. |
| **2a. Relative asset base, workers and nested frames** | The pane build loads its assets from a relative base (§6.1); fetches each worker's bytes and starts it from a `blob:` URL, new runtime code at the four worker sites (§6.5); and stops sending `frame-ancestors` on nested relay responses so an opaque middle ancestor cannot refuse a legitimately nested frame (§6.6). | At `/`, every built asset URL resolves exactly as today. Under a prefix, each one resolves inside it, including lazy chunks and CSS `url()`. No worker is sourced from an `http(s)` prefix URL (grep the build output): each is a `blob:` URL built from fetched bytes. A widget or MCP-app frame the pane nests is not refused by a nested relay response's `frame-ancestors`, checked in the pane-CSP builder's test; the outer relay response still carries `frame-ancestors 'self'`. Needs a browser check (§6 items 5–6). |
| **2b. Runtime base** | The runtime base for API, WebSocket, router, worker and media URLs (§6.2), split by client if its first count of call sites passes 400 changed lines. The remote starts advertising `pane_relay: 1`; this is only a readiness signal the hub records, and the hub never acts on it until Phase 4 flips the setting to `auto`, so advertising it before the SPA is relay-capable changes no behaviour. The hub API stops returning the remote token to the page for a relayed pane (§3). | With no prefix, every URL the SPA builds is byte-identical to today's, checked over the URL builders. Under a prefix, every one starts with it. A relayed pane's warm-pane state carries no remote token, checked on the mint and refresh answers. |
| **2c. Build check and storage fallback** | The build check against raw gateway URLs; the in-memory storage fallback (§6.3). | The check fails on a raw `/api` URL added anywhere. In an opaque frame the SPA boots without a storage exception. Blocked on open question 4 (whether an in-memory draft store is enough for the phone case, or the pane needs a parent-held store over the MessagePort). |
| **3. MessagePort channel** | The pane-started handshake and port (§6.4), used by direct panes too, with `postMessage` kept as the fallback for a remote that does not open a port. | Every parent↔pane message type goes over the port. A pane that reloads gets a fresh port and the old one is closed. A fixture of an old remote that never opens a port still works over `postMessage`. Direct panes behave as today in the existing `InstancesViewport` tests. Blocked on open question 5 (that a chained crew's adoption message over the port needs nothing from the pane's origin). |
| **4. Pane switch** | The parent picks the relay per §1, mounts the sandboxed iframe and renews the capability. `instances.pane_relay` default becomes `auto`. User text in every locale. | On a non-loopback HTTPS origin, a pane opens through the relay in an end-to-end test with the real built SPA and a fake remote. On loopback the direct pane is used. An old remote gets the card asking to update it. With the setting off, no capability is minted. An adversarial end-to-end test with a hostile fake remote shows that `Set-Cookie`, `Clear-Site-Data`, `window.open` of a hub URL, self-navigation to `/api`, a form POST to the hub, a `blob:` navigation and a root-relative redirect all fail to reach the hub's session. Before/after screenshots in en and de. Blocked on open question 2 (whether the 15-minute renewable capability is enough behind a same-host tunnel, or a one-time ticket traded for a rotating capability is needed where the peer pin cannot separate clients). |

App web origins in a relayed pane are left to a future RFC (open question 3).

## Backward compatibility

Additive. The mint route and the `/instance-pane/` prefix are new, and the relay is
off until Phase 4. A hub on loopback, an old remote, or the setting `off` all keep
today's direct pane or today's card. The remote's `pane_relay` field is new and
optional. No setting is renamed or removed, and no existing CSP source is widened.

## Security considerations

The threat this design guards against is a **remote crew whose dashboard the hub
does not trust**: a compromised remote machine, or a shared one. The relay must not
give such a remote anything on the hub a direct pane does not have. §4 and §5 are
where it holds. Ranked by what would hurt most if it broke:

1. **Same-origin escape.** Only the opaque origin stands between the remote's
   scripts and the hub's owner session. It holds through both the iframe `sandbox`
   attribute and the `CSP: sandbox` response header, so a top-level navigation to
   the relay URL stays opaque. The Phase 4 adversarial test exists for this risk.
2. **Cookie writes and storage wipes.** Cookies are keyed by host, not port or
   path, so one `Set-Cookie` relayed from the remote could overwrite the hub's own
   `mc_token_<port>`, and a relayed `Clear-Site-Data` could clear the hub origin's
   storage. The response allowlist drops both.
3. **Reaching the hub's routes.** The pane sends no hub cookies (opaque origin),
   and its CSP keeps its fetches and form posts inside the prefix. The relay route
   reads only the capability and never accepts hub auth.
4. **A leaked capability** gives the holder that one pane, from the peer that
   minted it (but see the §2 proxy caveat: behind a same-host proxy the pin does
   not separate clients), for at most 15 minutes per renewal and 1 hour in all,
   bounded by size and rate. It cannot mint another capability, which needs the
   owner's session.
5. **Forwarded-peer spoofing.** The request allowlist drops `Forwarded`,
   `X-Forwarded-*`, `X-Real-IP` and `Tailscale-*`, so the remote sees the hub as the
   only peer.
6. **The remote token** stays on the hub on the relay path, the reverse of today's
   `?token=` in the frame URL.

**For the security review: the five points where the accepted design would allow
what main refuses today.** Nothing changes at merge, because the status stays
`draft`; these are the spots to weigh before accepting the design.

1. **Auth exemption** (§2 "Binding", Phase 1a). A request under `/instance-pane/<capability>/`
   carries no hub credential, and Phase 1a exempts that prefix from the hub's auth
   middleware. The capability in the URL is the only proof, so the exemption is
   exact-prefix-plus-valid-capability, not prefix alone.
2. **Origin rewrite** (§3). The hub replaces `Origin: null` with the forward's own
   origin, on HTTP and on the WebSocket handshake. On main, `check_origin`
   (`src/kiro_crew/dashboard/origin.py`) refuses `null` as an opaque origin and
   the WebSocket check follows it, so the hub becomes the remote's only CSRF
   boundary for both.
3. **CORS** (§4). Relay responses answer the opaque pane's `Origin: null` loads
   with a CORS header and no credentials. Main already does this narrowly:
   `handlers/webapp_preview.py` answers `*` for module JS, wasm and fonts only, and
   `app_frame.py` and `routes_static.py` answer `null`. The open choice is `*`
   versus `null` and which content types carry it (§4, open to the reviewer).
4. **CSP** (§5). The relay route is the one place `_BASE_CSP` is not sent as is.
5. **Default change** (§1). Phase 4 changes `instances.pane_relay` from off to
   `auto`, so a hub on a public origin relays panes without the owner opting in
   per pane.

The Security Scope Review that blocked #15720 asks which legitimate operations a
change newly refuses. On loopback, with an old remote, or with the setting off,
nothing is refused. On the relay path, only the headers in §3 and §4 are dropped.
Phase 1a lists every dropped header in its PR body.

## Alternatives considered

- **Publish each forward port through the tunnel.** Rejected: one more exposed
  endpoint and tunnel rule per crew. Crew Tunnel and Tailscale Serve publish one
  port.
- **Sibling hosts (`crewA.<host>`).** Rejected: no wildcard DNS or TLS on the
  tunnels in use.
- **A literal same-origin iframe (no sandbox).** Rejected: the remote would read
  the hub's DOM, cookies and storage, and call the hub's owner APIs.
- **Put the remote token in the relay URL, as the direct pane does.** Rejected: a
  long-lived remote token in a URL that rides the public tunnel. A short
  capability over a token the hub keeps is narrower.
- **Rewrite the remote's HTML in the relay.** Rejected: brittle against every
  build change, and it puts an HTML parser on the trust boundary. A relative
  asset base and a runtime base are fixed in the SPA once.
- **A service worker that rewrites `/api` inside the pane.** Rejected: opaque
  origins cannot register service workers, and one on the hub origin would have
  the hub's power.
- **Only native chat (#6180).** Kept as a separate path. It covers chatting from a
  phone, not the rest of the remote dashboard, which is what #28937 asks for.

## Known limitations

- **A front that signs in every request.** Some dashboards are reached through a
  front that authenticates each request by its own browser cookie: an SSO-gated
  HTTPS tunnel, an authenticating reverse proxy. The relay cannot work there. The
  relayed pane is an opaque origin by design (§5: the pane CSP's `sandbox` has no
  `allow-same-origin`, and the frame carries `RELAY_PANE_SANDBOX`), so its module
  scripts, CSS and `fetch` calls go out with no cookies and with `Origin: null`,
  and the front refuses them before they reach the hub. Only the frame navigation
  carries the cookie, so the mint succeeds and the pane document loads, but the
  pane never announces readiness. This is a limit of the design, not a relay bug,
  and the design is not changed for it. The dashboard detects it instead
  ([#53552](https://github.com/kirodotdev/KiroCrew/issues/53552)): once per page
  load on a non-loopback origin it sends an anonymous
  `GET /api/health` (`credentials: 'omit'`, `redirect: 'manual'`). A 401, a 403 or
  a redirect means the front signs in every request, and the needs-a-local-address
  card then gives the loopback route (the dashboard on the gateway machine, or an
  SSH forward of the dashboard port and the crew's forward port opened as
  `http://localhost:<port>`) instead of the steps that turn the relay on.

## Open questions

1. **Does the remote accept the relayed session on every route kind?** Phase 1a
   checks pages, `/api` and static files against `token_auth.py`, and Phase 1b
   checks WebSockets. If a route needs a request header the relay cannot give it,
   that phase proposes the smallest remote-side change before Phase 4.
2. **Capability in the URL.** 15 minutes with renewal and a 1-hour cap is a
   proposal. A one-time ticket on first load, traded for a rotating capability,
   would shorten exposure further, at the cost of a bootstrap step every pane
   reload needs. Is the simpler form enough with peer binding? Behind a same-host
   tunnel or reverse proxy (the #28937 setup, §2) the peer pin does not separate
   clients, so this case is where the ticket earns its cost; weigh it there in
   particular.
3. **App web origins in a relayed pane.** An app web origin is another origin on
   the remote's forward port (`remote-crew.md:155-159`). Relaying it needs its own
   capability and policy. This is a future RFC.
4. **Mobile limits.** Opaque origins lose `localStorage`, so pane drafts last only
   while the pane is open. Is that acceptable for the phone use case, or does the
   pane need a parent-held store over the MessagePort?
5. **Chained crews.** A remote pane can list remote crews of its own, and the hub
   adopts one the pane connects as a top-level entry (`remote-crew.md:173-175`).
   In relay mode that adoption message travels over the MessagePort, and the
   adopted crew gets its own relay capability from the hub. The pane itself never
   relays further. Phase 3 confirms the adoption message needs nothing from the
   pane's origin.
