# Dashboard Token Authentication — Design Document

## Overview

Token authentication for the Kiro Crew dashboard. The owner mints a time-limited, HMAC-SHA256 signed URL from the CLI (`kirocrew token`) or via direct-message commands on Slack (`!dashboard` or `/kirocrew dashboard`), Telegram and Webex (`/kirocrew dashboard`), and Teams (`/dashboard`). An aiohttp middleware validates the token on every GATED request (query param or cookie fallback) and sets a session cookie on first use. A bypass route returns before validation, and that set is wider than static assets — see the bypass inventory below. The token is pinned to a peer key: the client address by default, or a `ts:node:` / `ts:login:` identity on a Tailscale path (`token_auth.TokenStateManager.bind_peer()`), so the pin is not always an IP. Ordinary loopback requests require token authentication (`token_auth.token_auth_middleware()`; `test_loopback_requires_token`). Internal routes have separate loopback-plus-`X-Internal-Secret` and mixed-route cookie-authentication branches. SEL coverage of token GENERATION is per caller, not intrinsic to minting: `generate_token()` itself logs only `nonce_evicted`, an eviction side effect, so a caller that does not log leaves its mint unaudited. The gateway's `--json-ready` startup path is that case — it calls `generate_token()` directly with no accompanying generation event.

`TokenStateManager` bounds concurrently valid link nonces with FIFO eviction, allowing multiple browser tabs and CLI sessions without unbounded link-state growth (`token_auth.TokenStateManager`). All in-memory link-session state is managed by that thread-safe component. Auth is **not** purely in memory: the persistent HMAC signing key `token_signing.key` and persisted revoked access-cookie nonces in `token_revoked_nonces.json` let signed cookies and per-session logouts survive a gateway restart. `POST /api/auth/logout` revokes one access cookie and its refresh chain; `kirocrew logout` advances the persisted revocation generation embedded in both token kinds, ending all established browser sessions and refresh chains; `kirocrew logout --link <url>` ends one **credential family** only (`token_secret`, `RevokedNonceStore`, `revocation_gen.py`; see *Credential families* below).

The dashboard also issues a paired **refresh cookie** (`mc_refresh_{port}`, HttpOnly, path-restricted to `/api/auth`) alongside the access cookie on initial token-URL use, except for a `no_refresh` link and an app token, which get none (`test_renewal_never_widens.py`). The SPA calls `POST /api/auth/refresh` before the access cookie expires to rotate both cookies, so an active browser can continue without another `!dashboard` / `kirocrew token` link. Refresh tokens are HMAC-signed with the persistent `token_signing.key`; `RefreshStateManager` permits only the chain-head replay under its source-IP grace conditions, and any other consumed-`jti` replay revokes the chain (`test_tr_u_22a_grace_accepts_only_chain_head`).

An existing dashboard session can recover another browser with `POST /api/auth/mobile-link`. The endpoint requires the normal access-cookie session and an allowed same-origin request; it refuses unauthenticated and app-scoped callers. It returns a normal signed URL token plus `Cache-Control: no-store`. The response may also carry `image`, a PNG data-URI QR code of that same URL that the Connect-your-phone dialog shows; the encode runs off the event loop, a failed encode drops the field and still returns the link, and the URL is never logged on either path; the browser uses that token through the ordinary link-to-cookie exchange, which establishes a separate access cookie and a refresh chain. The dashboard presents this as the left rail's **Connect your phone** dialog, so a mobile browser whose storage was cleared can be restored without exposing a raw token prompt. The returned link has the normal five-minute click window, is built only from the configured external dashboard origin, and must be transferred only to the intended device.

The dialog that showed the link closes once the link has been opened, and the Settings card that showed a tailnet code replaces it with "Your phone is signed in." Both ask `POST /api/auth/mobile-link/status` with body `{"token": <the link>}` as the code appears and then, while the tab is visible, every 2 s for the first 30 s, every 5 s until 2 minutes and every 10 s after that, until the link's click window ends: about 52 reads over a five-minute window (`website/src/hooks/useLinkRedeemed.ts`, a React Query read). A 404, a 401 or a 403 that is not a session renewal stops the asking and leaves the dialog as it was; any other failed read (a dropped connection, a 5xx, a 429) is asked again at the next interval. While the answer is unknown, a failed read other than the 404 and the session-renewal 403 is shown under the code through `ErrorNotice` ("Could not check whether your phone has signed in.") and goes away once a later read succeeds. Coming back to a hidden tab asks once more, even past the click window, while the link is still unanswered. The route answers `{"redeemed": bool}` with `Cache-Control: no-store`, and nothing else about whoever opened the link. `redeemed` is whether the link's nonce is on the revoked-nonce denylist, so the route keeps no state of its own. The link-to-cookie exchange writes that entry the first time the link is opened, in any browser, the minting one included; `POST /api/auth/logout` presenting the link itself as the session cookie writes it too. So `redeemed` means the link was used, which the dialog reads as the phone having signed in; it cannot tell which device used it. It answers only the credential family that lent the link: the link's signature must verify, it must be a link (not a session, refresh, app or connector token), and the first entry of its `ancestors` claim, the lender's family, must equal the family of the caller's own validated credential (`mobile_link_status.link_redeemed`). A browser signed in from the same original link shares that family and can ask too, but only about a link it already holds in full; a link the phone lends on answers the phone, not the laptop. The answer does not depend on the link's click window, so the route still answers for a link past it until the denylist entry lapses at the link's `session_exp`. A link token that is malformed, not this gateway's, or lent by another family, and a caller with no session token of its own (a tailnet-direct or relayed caller), all answer one `404 not_found`, so the route does not say whether a link exists or whose it is; the dashboard does not journal that 404 (`jMobileLinkStatus`). A body that is not a JSON object answers 400, a wrong content type 415 and one over 8 KiB 413, none of which depends on the link. It sits behind the token middleware like any other route (the link in the body is never read as a credential), requires an allowed same-origin request and refuses app-scoped callers. The handler writes no SEL row of its own because it is polled; the middleware's `dashboard.token_auth` row, which names the path only, is written as for every admitted request, which is why the reads thin out the longer a code stays up. A relayed instance pane never reaches it (`instance_pane_route_class._DENY_CREDENTIAL`). A session whose family changed after it minted (a fresh sign-in on the laptop) gets the 404 and its dialog stays open (`test/test_mobile_link_status.py`).

The refresh scheduler is mounted by `DashboardBootstrap` outside the first-run
Kiro CLI prerequisite gate. A cold browser with a stale access cookie can
therefore rotate its refresh cookie even while the main dashboard tree is not
yet mounted, rather than being trapped behind the setup screen.

The scheduler fires one hour before `session_exp`, measured on the page's clock,
and never sooner than 5 s. Its delay is also capped at `2 ** 31 - 1` ms (about
24.8 days), the longest delay `setTimeout` honours. A longer delay overflows and
fires at once, so a page clock months behind the gateway's would refresh on every
load, and a second context presenting the same refresh token would revoke the
chain (`useRefreshScheduler.test.tsx`). When `session_exp` is further away than
the cap, the refresh runs early at the cap and the next timer is scheduled from
the rotated `session_exp`.

The first-run Kiro CLI routes (`GET /api/kiro-prerequisite` and
`POST /api/kiro-prerequisite/repair-specs` — Kiro Crew neither installs the CLI
nor signs in, so there is no install or login route) are deliberately **not**
token-bypass or internal-secret routes. They inherit normal dashboard-user authentication,
Host validation, POST CSRF protection, app-token deny-by-default scoping, and
SEL API auditing. Each handler also rejects every non-empty app claim even if
the app manifest declares this API prefix. The browser's
`X-Session-Key: dashboard:ui` is correlation metadata, not authorization.

### Multi-tab grace window (chain-head-only)

Rotation-on-use races when a refresh POST is duplicated (network retry / double-fire) or two tabs sharing one cookie jar fire near-simultaneously: tab A refreshes `jti1→jti2`, and the just-consumed `jti1` is presented again. To avoid falsely revoking the whole session on this benign single-refresh race, `RefreshStateManager` retains **exactly one** recently-consumed jti per chain — the single most-recently-rotated one (the **chain head**) — together with its freshly-minted replacement pair. `grace_replacement()` accepts a replay **only when the presented jti equals that chain head**, subject to same-source-IP and the 60s window (measured from when the refresh handler starts on the request, on both the wall clock and a clock that keeps counting through a suspend, `platform_compat.deadline_now()`, so setting the wall clock back cannot extend it, even across a suspend; `test_refresh_grace_clock.py`), and re-serves the head's replacement pair (which carries the current live, not-yet-consumed refresh token) instead of minting another rotation. Each consumption overwrites the entry, so the retained pair is always the live head and a slow response can never roll the shared jar back to an already-consumed jti.

**Reuse-detection posture:** Grace is chain-head-only: only the most recently consumed `jti` can receive the live replacement pair under the source-IP grace conditions; replay of an older rotated `jti` is token reuse and revokes the chain (`test_tr_u_22a_grace_accepts_only_chain_head`). The accepted trade is multi-tab UX: a second stale tab can be logged out after another tab rotates the chain. `_client_ip` is `request.remote`, following `X-Forwarded-For` only where the deployment trusts it. The grace entry is in-memory only, so a gateway restart drops the entry and a lagging tab re-mints via the token URL. Any change to the chain-head-only rule, to `_client_ip`/XFF trust, or to head-serving behavior changes this security contract and must update this section in the same commit.

### Refresh rate-limit bucket bounding (fail-closed cap)

`POST /api/auth/refresh` charges a call that hands out a credential (a grace replay or a mint) to its refresh chain, after the signature, peer-binding, reuse and credential-family checks have passed, so a refused call never spends a chain's allowance and reuse detection still revokes a chain whose bucket is full. A refused call (no refresh cookie, an invalid token, a peer-binding or family refusal) is charged to its source IP instead, and a request with no source IP is refused with 429 before any check. Because a valid call is no longer charged before the work it queues on the shared executor (a peer-bound call's tailnet identity check, a duplicate's wait for its pending rotation), at most `_REFRESH_WORKER_SLOTS_MAX` (8) such jobs run at once. Over that, an identity check is refused with 429, and a duplicate whose rotation is still pending gets the 503 retry answer, both before anything is queued. A consumed token with no pending rotation needs no wait and still revokes its chain. Behind a proxy every client shares one source IP, so a flood of refused calls there limits only other refused calls, never a valid chain's refresh (`test_auth_refresh_limiter_key.py`). Chain and per-IP buckets share one map. The map is bounded two ways: a periodic sweep reclaims stale or empty buckets without evicting a live bucket, and a hard cap fails closed so a previously unseen key is denied rather than admitted by evicting a live bucket (`test_tr_u_15g_rate_buckets_hard_capped`). Under a sustained flood or heavy key churn, a legitimate previously unseen chain or source can be denied refresh; an unconditional sweep runs when insertion is refused to reclaim dead buckets without dropping a live one. Any change to the cap, eviction or sweep behavior, or this availability trade changes this security contract and must update this section in the same commit.

### Dashboard client: who owns browser-side recovery

Portability export and import use direct fetches rather than the API client's
transport. Their error branches pass the response status and parsed refusal to
`noteStaleOwnerResponse`, raising the existing re-authentication prompt only for
`401 stale_session_reauth`. Inline refusals remain visible; generic 401 and owner-only
403 responses do not raise that prompt. The import preview runs the same owner gate
but goes through the API client's transport, so its refusal stays inline.

The browser half of refresh and re-authentication is split by responsibility
across a few frontend owners. None of them authorizes anything: authorization
stays on the gateway, in the token middleware and in the handler-level owner
gate whose `owner_only` and `stale_session_reauth` refusals the client only
surfaces, and `X-Session-Key: dashboard:ui` stays correlation metadata.

| Responsibility | Owner |
|---|---|
| Proactive rotation before the access cookie expires, and the cold-start `GET /api/auth/me` → `POST /api/auth/refresh` recovery | `website/src/hooks/useRefreshScheduler.ts`, mounted by `DashboardBootstrap` outside the prerequisite gate |
| The one in-flight `POST /api/auth/refresh` that every trigger shares, which runs until it settles (no deadline, so a late rotation still installs its cookies and a late 401 still reaches the scheduler); the count of rotations it made in this page; and `waitForRefresh`, which a read waiting on it gives up on after `RENEWAL_WAIT_MS`, letting go of the refresh then, and calling the reader back once per key if that refresh rotates the session later. A refresh carries one handler for all its waits, however many time out | `website/src/api/refreshOnce.ts` |
| One more try for a read that opts out of the default retry and was refused with a 403 `X-Auth-Required` (the phone-connection methods, the milestones read, the first-run owner check): only once a refresh rotated the session after the read went out: at once when one already has, even while another refresh runs, else after waiting for one still in flight for at most `RENEWAL_WAIT_MS`. With the banner up no refresh runs, so the read is not sent again; a failed refresh, none at all, a second refusal or a proxy's sign-in page leaves the read failed. When the wait ran out and that refresh rotates the session later, `readQueryAfterRenewal` reads its query once more if it is still failed (the phone-connection methods, the milestones read, the owner check), once until a read of it answers, so a late read the gateway refuses again, whose own refresh also answers late, does not start the next | `website/src/api/readAfterRenewal.ts` |
| The `X-Session-Key` default, the request helpers and the `j`/`jNullable`/`jInstancesDisabled`/`jCrewBoard`/`jSlotEnvironment`/`jSharedCrewPreview` parsers (the last four read one route each and do not journal its expected denial: `/api/instances`' 403 from a disabled control plane, `/api/crew-board`'s 404 `no_ledger`, and the 403 `owner_only` that the slot-environment read and the Shared Crew preview read answer a caller that is not the dashboard owner, which their readers do not retry); the warm-path silent refresh on a 403 `X-Auth-Required`; the embedded-pane hand-off; the re-auth banner with its in-place `GET /api/auth/me?token=` exchange; the 401 `stale_session_reauth` prompt; and the sign-in instruction shown in place of the gateway's own refusal reason, which for a refused pasted link answered with `code: "invalid_signature"` is its own instruction (`api.client.sign_in_url_not_verified_here`: this address may reach a different Kiro Crew, for example through a forwarded port, or the URL may not have been copied in full, so make sure the address reaches the Kiro Crew meant and run `kirocrew token` there; for that refusal alone the banner also reads the public same-origin `GET /api/health`, and when the reply carries a `gateway_id` of 32 lowercase hex characters, which the gateway sends only to a caller it sees as direct-local, one more sentence, `api.client.sign_in_page_gateway_id`, names the first 8 characters of the id of the Kiro Crew serving the page beside the one `kirocrew token` printed with the URL, built in `website/src/api/signInGatewayId.ts`; the first sentence shows at once and the read, which has no deadline, never holds it or the next pasted URL; no id, a non-JSON reply or a failed read leaves the first sentence alone) and for every other refusal, which fetches nothing more, a non-JSON body included, `api.client.token_not_accepted`; a pasted or scanned URL with no `token` sends no exchange and gets `api.client.not_a_sign_in_url` (the URL has no sign-in token, so paste the sign-in URL `kirocrew token` prints), worded once in the helper the paste field and the QR scan share | `website/src/api/client.ts` |
| The `api` object's endpoint methods, grouped by domain under `website/src/api/client/`, each module built on the transport above rather than its own; the mobile sign-in mint `POST /api/auth/mobile-link` is `mobileLoginLink` in `website/src/api/client/remoteAccess.ts`, beside `mobileLinkStatus`, the read of whether that link has been opened. Four methods stay defined in `client.ts`: three that other docs or the i18n gate pin there, and `wakatimeExportDownload`, which reads a sibling through `api` at call time | the domain endpoint modules |
| The words for an interposed proxy's sign-in page, and the generic error text other failures render with | `website/src/api/edgeAuthChallenge.ts` and `website/src/api/apiError.ts` |
| The sign-in command the banner and the other sign-in sentences name: the catalog's `kirocrew token`, or, on a container gateway, the status payload's `sign_in_command` (`docker exec kirocrew kirocrew token`, set from the baked distribution stamp), put in each sentence in place of the catalog's command. Fed from the boot status read and every `dashboard` WebSocket frame, so a tab that boots with no session keeps `kirocrew token` | `website/src/api/signInCommand.ts` |

## Architecture

The sequence below is the Slack implementation. Telegram, Teams and Webex call
`generate_token()` directly and keep the credential in a direct conversation.

```mermaid
sequenceDiagram
    participant Owner as Slack Owner
    participant Handler as commands.py (_bang_dashboard)
    participant Allowlist as allowlist.py (send_dashboard_link)
    participant TokenGen as token_auth_tokens.py
    participant Browser as Browser
    participant MW as Token Auth Middleware
    participant App as Dashboard App

    Owner->>Handler: !dashboard [TTL]
    Handler->>Allowlist: send_dashboard_link(slack, user_id, ttl)
    Allowlist->>TokenGen: generate_token(user_id, session_ttl)
    TokenGen-->>Allowlist: signed token string
    Allowlist-->>Owner: DM with URL containing ?token=...

    Browser->>MW: GET /?token=abc123
    MW->>TokenGen: validate_token("abc123")
    TokenGen-->>MW: valid (user_id)
    MW->>TokenGen: generate_token(user_id, remaining_ttl)  [session exchange]
    TokenGen-->>MW: fresh session token "xyz789" (distinct nonce)
    MW->>MW: bind IP to xyz789, set mc_token_{port}=xyz789 (max_age from session_exp)
    MW->>App: forward request
    App-->>Browser: dashboard page + Set-Cookie (xyz789, NOT the URL token)

    Browser->>MW: GET /api/status (cookie: mc_token_5476=xyz789)
    MW->>TokenGen: validate_token("xyz789", use_session_exp=True)
    TokenGen-->>MW: valid
    MW->>MW: check IP binding
    MW->>App: forward request
```

> **Token→session exchange (CWE-613).** The sign-in link token that appears in
> URLs / Slack DMs / terminal history / access logs is NEVER reused as the
> long-lived session cookie. On first (query-param) auth the middleware mints a
> **separate** session token (fresh nonce, same identity, same remaining
> lifetime) and sets *that* as the cookie. Leaking the link therefore exposes
> only its 5-minute click window, not the 20-hour session credential. Combined
> with per-session revocation (`revoke_access_cookie`), an individual leaked
> session can be killed without the global generation bump.

Middleware chain, outermost first (the explicit list `start_dashboard` in `server.py`
installs through `_install_dashboard_middlewares` in `server_runtime/middleware_chain.py`;
the gates after `spa_fallback` are appended by their lifecycle registrations, and
`team_config` only when the shared Crew preview is on):

```mermaid
graph LR
    L[route_latency] --> K[card_turn_arrival] --> J[contract_refusals] --> R[relay_ingress] --> H[relay_header_strip] --> Z[deny_audit] --> O[app_web_origin] --> V[relay_origin] --> A[host_canonical_redirect] --> B[host_validation] --> X[reject_compressed_body] --> C[no_cache] --> D[csrf] --> E[token_auth] --> Q[redaction_audience] --> F[sel_audit] --> T[card_turn_delegation] --> S[slot_ownership] --> G[spa_fallback] --> W[_workflow_ready] --> P[_crewmate_prune_gate] --> N[team_config] --> Y[_change_card_hook] --> I[teammate_rules]
```

1. Route latency is outermost, so it times the full in-gateway handling, and the
   deny-audit boundary sits inner to it only
2. The relay-path header rule (`relay_ingress`, see
   [Relay-delivered requests](#relay-delivered-requests)) verifies a request the
   in-process relay client handed over and serves it with every `x-kiro-relay-*`
   header removed, before any other layer reads one; every other request it hands
   on unchanged. The client-sent strip (`relay_header_strip_middleware`,
   `dashboard/relay_headers.py`) sits just inside it and is the one place a
   client-sent relay header is dropped. Just outer to both, `contract_refusals_middleware`
   (`dashboard/crew_api_contract_refusals.py`) rewrites the error of any inner layer into the
   Crew API's shape, on `POST /v1/crew/chats`,
   `POST /v1/crew/chats/{chat_id}/messages`, the same chat's `/cancel`, `/close` and `/reopen`,
   `DELETE /v1/crew/chats/{chat_id}/queue/{message_id}` and
   `POST /v1/crew/chats/{chat_id}/queue/{message_id}/run` alone. A `Host` that `parse_app_host` or
   `parse_relay_host` takes keeps the answer of that web origin's own router, and a request
   aiohttp itself refuses reaches no layer
3. The host barriers and CSRF reject a wrong `Host` and a cross-origin mutating
   request before token auth runs
4. Token auth validates identity
5. SEL audit logs the authenticated operation
6. The per-slot checkpoint (`slot_ownership_middleware`,
   `dashboard/slot_ownership.py`) decides an app caller's reach on every
   `/api/chat/slots/{slot}/*` route before its handler runs. It reads the `app`
   claim token auth published, and a refusal it answers is inside the SEL audit
   record. It is not an auth layer: a request with no app claim passes it
   untouched, except that an internal caller off the host acts only on its own
   slot on a few routes ([below](#session-less-internal-calls-from-a-sandboxed-process)).
   Behind that decision it holds a request for the saved chats a restart has not
   brought back yet (`dashboard/tab_waits.py`; an app's request waits before it, and
   only for a chat of the app's own).
   Contract: [App Kit platform §13](app-kit-platform.md).
   Just outer to it, `card_turn_delegation_middleware` (`dashboard/card_send.py`,
   dashboard only) answers 403 `card_turn_delegation_refused` on a delegation route
   called from a session running a Dashboard card's turn, and `remote_credential_caller`
   on the same routes from a remote credential's, also after it has ended, and
   `app_turn_delegation_refused` from a local grant's session
   (`crew_api_app_turn.grant_of_request`); the matching
   `card_turn_arrival_middleware`, just inside route latency, records whether that
   session ran a card turn as the request arrived.
7. `_workflow_ready` (`_register_workflow_lifecycle`) answers 503 on `/api/workflows`
   until the workflow service is ready, and `_crewmate_prune_gate`
   (`_register_crewmate_prune_gate`, dashboard only) holds every mutating request,
   and any request under `/api/members` or its Crew API twin
   `/v1/crew/owner/bots`, until the Bot prune settles, 503
   past its timeout.
   Both RETURN their refusal, inner to `sel_audit`. With the shared Crew preview
   on, `team_config_middleware` (`shared_crew/lifecycle.py`) answers 403 to a
   shared teammate while the tailnet identity config cannot be read. Innermost,
   `teammate_rule_middleware` (`shared_crew/teammate_gate.py`, both servers) refuses a
   Shared Crew teammate what only the owner may do
   ([shared-crew § What a teammate may do](shared-crew.md#what-a-teammate-may-do)). Just
   outer to it,
   `_change_card_hook` (`_register_change_card_hook`) runs
   `change_card_middleware` (`dashboard/handlers/change_cards.py`) on the routes
   in `change_card_catalog.HOOKED_ROUTES` only. The owner's answer to a card over
   the Crew API (`POST /v1/crew/owner/cards/{card_id}/decision`,
   `dashboard/crew_api_owner_cards.py`) has passed every layer above as itself; it
   then runs each step of the card's plan through `change_card_middleware` and the
   step's route in the same process, on a request made from the owner's verified
   request (its claims, not new ones), and writes one SEL row per step.

Between `deny_audit` and the host barriers, a request for an app web origin
(`<app>.apps.localhost`, `apps/app_web_origin.py`) or a relayed Crew's browser
origin (`kcr-<sid>.localhost`, `relay_viewer/browser_origin.py`) is served or
refused there and reaches no dashboard layer. Just inside token auth,
`redaction_audience_middleware` (`dashboard/redaction_audience.py`) runs the
handler of a request the owner does not alone read with every redaction pass on.

`deny_audit` (`_make_deny_audit_middleware`, installed on both entrypoints) is
outer to every barrier that can refuse, and `sel_audit` is inner to all of them —
so a 401/403 a barrier RAISES is recorded because of where the boundary sits,
not because that deny site remembered to call `_audit_denied`. It records only a
raised 401/403 on a request no layer has CLAIMED (`origin.AUDIT_CLAIMED_KEY`,
set via `origin.mark_audit_claimed`), and a layer claims exactly when it wrote
the specific record itself: the two barriers through `_audit_denied`, `sel_audit`
for the mutating `/api/` requests it actually logs, and the two WebSocket-origin
handlers that log their own denial. `token_auth` RETURNS its 401/403 rather than
raising and audits each itself, so returned responses are not inspected. Not
claiming is the safe direction — the boundary then records the refusal under a
generic reason. Four refusing layers sit inner to `sel_audit`, and each RETURNS
rather than raises, so the boundary never sees them: the card-turn delegation
check (a 403 it audits itself), the per-slot checkpoint (a
404, plus its own `app_isolation` row for a slot that exists) and the two appended
gates (`_workflow_ready`, `_crewmate_prune_gate`, each a 503). With the shared Crew
preview on, `team_config` is one more (a 403 it audits itself).
`sel_audit` writes no row for a request that a handler marked counted with
`origin.AUDIT_COUNTED_KEY`. It returns the response at once. The window's summary
row records a repeated app token refusal, as § *A refusal repeated is counted* says.

`relay_ingress` sits OUTER to `deny_audit`, on both entrypoints, so every layer
inside it (the boundary's forwarded binding included) sees the request it hands
on: stripped of relay headers, or rewritten as relayed. It RETURNS its own
refusals and records each one itself (`relay_ingress` rows, source `kiro_relay`),
so the boundary never needs to.

An LTS build adds one layer to both chains, right after `token_auth`: the
LTS gate middleware (`dashboard/lts_gate_middleware.py`), which
while the gate is closed denies everything but the login routes. It RAISES its
403, so `deny_audit` records it. An `oss` build installs nothing. Contract:
[platform-context § LTS gate](platform-context.md#lts-gate-login-half).

## Components

### 1. `token_auth.py` — Token Generator, Validator & Middleware

Location: `src/kiro_crew/dashboard/token_auth.py`

`token_auth.py` keeps the middleware and is the import path for every name below: a
mirror facade (`kiro_crew._facade_mirror`) that serves what its owners bind and sends a
patch of `token_auth.<name>` to every owner holding it. Owners never import it. New work
goes to the owner of its responsibility:

| Owner | Responsibility |
|---|---|
| `token_auth_paths.py` | Requests that skip token auth (static assets, self-authenticating webhooks, CSRF exemptions, the SPA shell and app-window paths), and the refusal and auth-log helpers |
| `token_auth_tokens.py` | Minting, validating, pinning and revoking session tokens; app secrets; the per-process token state |
| `token_auth_app_scope.py` | What an app token may reach: its namespace and its manifest `permissions.api` prefixes; the refusal body when it reaches past them, worded by `app_scope_refusal.py` (not a facade owner) |
| `token_auth_callers.py` | Unix-socket peer verification, and attributing a request to its app, cron job, sub-agent, workflow run (a step of a run an app started is that app's, [app-kit-platform](app-kit-platform.md) §53) or member |

#### Token Format

`base64url(payload).base64url(HMAC-SHA256-signature)` where payload is compact JSON:

```json
{"sub":"U1234ABCD","exp":1711000300.0,"session_exp":1711003600.0,"iat":1711000000.0,"nonce":"…","gen":0,"fam_v":"1","kind":"session"}
```

`generate_token` always emits these seven claims: `nonce` makes each token distinct,
`gen` is the revocation generation `validate_token` compares against the persisted
value, and `fam_v` marks a token whose credential family `kirocrew logout --link` can
revoke (see *Credential families*). `app`, `prompt`, `peer_key` and the scoping claims
below are added only when set.

A token that carries a `prompt` is capped at `LINK_TOKEN_MAX_CHARS` (3,000)
characters. The prompt is signed into the URL as ASCII-escaped JSON, so a long or
non-ASCII message makes a long link, and Slack splits a message line at about
4,000 bytes. A cut link fails its signature, so it signs nobody in, and a channel
challenge link never opens its window. When the token would pass the cap,
`generate_token` drops the `prompt` claim and logs a warning; the other claims
stay. The dashboard still reconnects to the signed `session_key`, or creates a
session and links it to the signed `channel` + `thread_ts`. It skips prompt
prefill and auto-send when no prompt is present; the message is still in the
chat it came from (`test_token_auth_link_prompt_size.py`). A token with neither
a prompt nor Slack context does not route a session.

`kind` is `"session"` only on a token minted as a session: the middleware's
link→session exchange and the refresh rotation pass `generate_token(...,
session=True)`. Every other dashboard-user token omits it and is a sign-in link.
It is reserved, so `extra` can neither set nor strip it
(`test_the_session_claim_cannot_be_set_or_stripped_through_extra`;
`test_skipping_nonce_registration_does_not_make_a_session`).

`owner_mint` (`token_auth_tokens.OWNER_MINT_CLAIM`, value `"1"`) marks a token
minted FOR the owner: the desktop `/api/token/local` bootstrap, the startup and
`KIROCREW_READY` links, the owner's Slack session deep link
(`messaging_api/proactive_send.py`), and the `/kirocrew dashboard` / `!dashboard`
link when the caller is the owner loaded into the Slack handler. A
messaging-allowlist user's link never carries it. The link→session exchange
copies it onto the session token, the refresh token carries it through every
rotation, and `_caller_bounds` copies it onto a link a session lends a phone. It
grants nothing: the owner gate reads it only to label an already-refused former
owner's session `401 stale_session_reauth` ([security](security.md)). A session
minted without the claim keeps the generic denial until one fresh sign-in.

Two expiry times:
- `exp`: link click expiry; query-param validation uses this claim (`token_auth.validate_token`).
- `session_exp`: cookie-session expiry; cookie validation uses this claim and refresh rotates the cookies before expiry (`token_auth.validate_token`; `test_tr_u_04_session_exp_within_max`).

Three optional claims scope a session more tightly than its `session_exp`, and
are mutually exclusive in practice because they answer the same question
differently:

- `no_refresh`: no refresh chain is issued at the token→session exchange, and any
  refresh cookie already held for this port is expired. `session_exp` therefore
  becomes a real ceiling instead of a starting value. Available for the
  phone-access QR by opting out of `dashboard.qr_session_until_restart`.
- `boot`: the session is scoped to the gateway PROCESS that minted it
  (`boot_id.current_boot_id`, a per-process value that is never persisted).
  Validation rejects a mismatch on both the link and the cookie path, and the
  refresh chain carries and checks the same claim, so rotation cannot outlive the
  process. Idling does not end the session; a restart does, and so does letting
  the refresh credential lapse (its bounded refresh-session lifetime is renewed on each rotation; `test_tr_u_04_session_exp_within_max`). The rotated
  access token also keeps its address pin when tailnet identity trust is off,
  which a `no_refresh` session got for free by never rotating. This is the
  DEFAULT for the phone-access QR (`dashboard.qr_session_until_restart`, on by
  default) when identity-bound restart persistence is not enabled.
- `require_peer`: every request, including refresh, must resolve through the
  local Tailscale daemon to an allowed peer identity. This replaces the `boot`
  claim only when `dashboard.qr_session_persist_across_restart` is on together
  with `qr_session_until_restart`, `dashboard.tailscale.trust_identity`, and a
  non-empty `allowed_logins`. The guided **Phone access** setup atomically
  establishes those prerequisites from the daemon-reported local login, so its
  QR sessions survive gateway restarts and application updates without becoming
  usable by every member of a shared tailnet. The claim is enforced on the
  original link, every access-cookie path, and refresh: a daemon timeout or an
  otherwise unverified forwarded peer fails closed instead of falling back to
  the proxy's shared `ip:127.0.0.1` identity. The initial QR URL is a claimless,
  five-minute enrollment bearer; redeeming it from a verified allowed peer
  mints access **and** refresh cookies carrying that peer's HMAC-signed
  `peer_key`. Every later request and refresh compares the live daemon identity
  with that exact signed key (using the scope encoded by the issued key, even if
  today's `pin_scope` setting changed). After restart, only a matching original
  peer may re-establish the in-memory hot pin; another allowed node cannot claim
  a stolen cookie by arriving first. A pre-fix persistent cookie/refresh chain
  that has `require_peer` but no signed `peer_key` fails closed and requires one
  new QR scan. Any child mobile/QR link minted by a peer-bound session carries
  the same `require_peer` + `peer_key` pair, so delegation cannot widen it.
  When that key is not login-scoped (`ts:login:`), the phone-access QR refuses
  the mint instead (`403 caller_device_bound`): its child could sign in only the
  device already showing it. A login-scoped key still mints.

**An app token gets no refresh chain.** Its exchange mints a session cookie
that keeps `app` and `app_iat`, and no `mc_refresh_<port>`: a rotation mints a
plain session with no `app` claim, so one refresh would lift the app out of
its manifest scope and past its disable. When the session ends the app
re-exchanges its secret, as it does when its token is refused. A refresh cookie
the browser already held is not the app's and is left alone. A rotation carries
every bounding claim the chain has (`boot`, `require_peer` + `peer_key`,
`owner_mint`, `family`, `ancestors`, the embed ports) onto both halves of the new pair
(`test_a_rotation_carries_every_bound_onto_both_halves`).

### Credential families

A link's `nonce` names its **family**. The exchange stamps it as the `family`
claim on the session token and on the refresh chain, and every rotation carries
it (`token_auth_tokens.FAMILY_CLAIM`, `token_family`). A child link a session
lends a phone (`_caller_bounds`) keeps its own nonce as its family and lists
the lender's family and the lender's own ancestors, nearest first, in the
`ancestors` claim (`ANCESTORS_CLAIM`, `token_lineage`); the exchange, the chain
and every rotation carry `ancestors` beside `family`, so a grandchild that
session lends descends from both. A credential is refused when its family or
any ancestor is revoked: revoking the lender ends the child, the session its
exchange opened and that session's chain, while revoking the child ends only
the child and what it opened. `kirocrew logout --link
<url or token>` posts `{"link": ...}` to its own route, `POST /api/logout/link`
(`api_logout_link`: loopback or the same-user socket, plus `X-Local-Secret`, the
same check as `/api/logout`, which it shares), which answers
`{"ok": true, "scope": "link"}`. Its own route, not a body on `/api/logout`: a
gateway older than `--link` answers 404 there, or its token gate refuses the
unknown path first (`403 Token required`), and no session changes, where
`/api/logout` would ignore a body and revoke them all. The CLI reads either
answer as an older gateway, says nothing was revoked, names `kirocrew restart`
and plain `kirocrew logout`, and exits 1. `/api/logout` ignores its body, as it
always has. Every token this gateway mints carries the signed marker
`fam_v` (`FAMILY_MARKER_CLAIM`); a link without it predates families, its
sessions carry no family, and revoking it answers `400 legacy_link` pointing at
plain `kirocrew logout` instead of reporting them revoked. A session token with
no `family` claim answers the same: after an upgrade, one rotated from a chain
minted before families carries the marker but no family. Such a chain does not
rotate: every chain the exchange mints carries its link's nonce as `family`, so
a chain without one predates families. It may be one an app token opened when
app exchanges were given a chain, whose rotations drop the `app` claim, leaving
nothing that tells it from an owner's chain. `validate_refresh_token` refuses
it (`PRE_FAMILY_CHAIN_REASON`), so a browser that signed in before the upgrade
signs in again once its current session ends
(`test_a_chain_minted_before_families_does_not_rotate`). The route's
`revoke_token_family` records `family:<id>` in `RevokedNonceStore` until
`MAX_REFRESH_TTL_SECS` plus an hour from now. `validate_token` refuses a link or session of
that family or descended from it on both paths, and `validate_refresh_token`
refuses its chains, with reason `session revoked`; every other session stays
signed in. While the
denylist file cannot be read, every family-bearing credential is refused
instead (`session revocation state unavailable`), refresh rotation included.
The rotation and the exchange check the whole lineage again just before they mint a
refresh token, with no await in between, so a chain token minted while the
owner revokes cannot outlive the record. A revocation the store could not
write is reported as not done, the same as a per-session logout
(`RevokedNonceStore.revoke` answers False on a failed write as well as an
unreadable file). The link
needs only a valid signature, so an expired link still ends the sessions it
opened. A body that names no link, or a blank, non-string, unparseable or
unsigned one, answers `400 invalid_link` and revokes nothing. A record that
could not be stored answers `500 revocation_persist_failed`
(`test_renewal_never_widens.py`).

`require_peer` is no longer exclusive to the QR shape. An **ordinary** session
whose `?token=` exchange resolved a daemon-verified allowed peer also opens its
refresh chain with `require_peer` + that peer's `peer_key`, and the binding is
recorded server-side in `refresh_chains.json` (`chain_peers`) as a second
authority the presented token cannot influence. Rotation must satisfy every key
either authority names, so a refresh cookie stolen from allowed node A and
replayed from allowed node B is refused (`peer_identity_mismatch`) instead of
rotating and re-pinning the replacement access token to B. A refusal does not
revoke the chain — an unresolvable identity is a daemon blip as often as a theft,
and burning a 30-day credential over one would turn a recoverable hiccup into a
re-mint.

Three properties bound the change:

- **Roaming** is `pin_scope`'s decision, not this binding's. At `login` scope the
  pin key is the identity (`ts:login:<login>`), so a person's other device
  rotates normally. At `node` scope the ACCESS token was already device-pinned,
  so an unbound chain was the only thing making cross-device use appear to work —
  by laundering a fresh pin, which is the defect. `dashboard.tailscale.bind_refresh_chains`
  (default `true`) is the explicit opt-out for an operator who needs cross-device
  roaming at node scope and accepts that a stolen refresh cookie then renews from
  any allowed node.
- **Migration** is absence. A chain with neither the signed claim nor a
  `chain_peers` record is unbound, which is every chain outstanding at upgrade
  and every session opened with no verified peer, so nobody is logged out by the
  change itself.
- **Turning identity trust off later ends these sessions**, not just their
  rotation. The claim is carried onto BOTH halves of the rotated pair — dropping
  it on the access cookie would leave that credential with the same laundering
  shape one credential over, re-pinned to whichever allowed node presented it
  first after a restart — and an access cookie carrying `require_peer` fails
  closed when no peer resolves. So a session bound this way needs one re-mint via
  the `kirocrew token` URL after identity trust is switched off. This is the same
  fail-closed posture the `require_peer` QR shape already has, and the reason the
  claim is carried rather than confined to the refresh cookie.

The guided setup writes the base `config.json`, then reloads the merged effective
configuration. If user-owned `config.local.json` overrides any required identity
or persistence field, the endpoint returns `409 config_overlay_conflict` with the
conflicting dotted field names instead of claiming the phone is update-proof.
The safe base settings already written to `config.json` remain in place; the
endpoint does not roll them back because the user-owned overlay is the only thing
preventing them from becoming effective.
The 409 also carries `overrides`: each listed field that `config.local.json`
itself sets, with the value it holds there (`local`) and the `config.json` value
that applies once it is gone (`applies`). The card's **Fix this** shows those in
a confirm dialog; on confirm it calls `POST /api/tailnet/mobile/clear-overrides`
with the field names and then retries setup. That route has the same owner-only
guard as setup, accepts only the four fields setup can name, and deletes exactly
those keys from `config.local.json` under the config write lock and changes no
other key there.
An explicit effective `qr_session_until_restart=false` remains the supported
timed-session opt-out and is reported as a successful non-persistent setup.
The six `dashboard.tailscale` settings setup writes apply to the running gateway
(`dashboard/tailnet_live.py`): after a write the endpoint runs one config-watcher
cycle (`_hot_apply_after_write`) before it answers, so the trust in force
(`tailnet_live.current_trust`, not the one the setup request was admitted under)
already carries the new identity settings, and turning `enabled` on has made one
attempt to trust this machine's tailnet origin. It requests a restart only when a
persistent session still cannot be enforced by that trust: no watcher runs in this
process, or a degraded `dashboard` section deferred the change. The card reads the
setup status back after a setup that needs no restart, so the step it continues
from is the one the applied settings produced.

**Live tailnet trust.** Both entrypoints hold the governance-filtered trust in one
`TailnetTrustHolder` (`tailnet_live.install`), built by the same
`_resolve_tailnet_trust` at start and on every change to `trust_identity`,
`allowed_logins`, `pin_scope` or `bind_refresh_chains`. Token auth and the
handlers it admits read it with `tailnet_live.request_trust`, which pins one value
to a request the first time it asks, so a request running across a change is judged
by one trust from start to end. A connection the new trust refuses (a forwarded
tailnet peer whose login the new trust does not allow, or one admitted with no
verified peer once identity is enforced) has its transport closed, so a WebSocket or
event stream does not outlive its person's access; loopback and direct-listener
requests are not forwarded requests and stay. `enabled` off withdraws the tailnet
origin (kept when `dashboard.url` or `KIROCREW_CORS_ORIGINS` also names it); a new
`https_port` moves it after the governance check; either way a connection opened
from the origin it withdrew is closed too (`TailnetTrustHolder.close_from`: its
`Origin` is that origin, or its `Host` names a host no longer trusted), so its
page reconnects and is judged as a new request. `enabled` on makes one attempt and
leaves background recovery running when the daemon is not ready. A degraded
`dashboard` or `dashboard.tailscale` section defers every one of these, so the trust
and origin in force stay until the document validates. Under the Shared Crew preview
a tailnet path turned on live installs the derived access set, as one on at start
does, and `access.renote_tailnet` records the path again.

All three are CLAIM-GATED: a token without the claim is not checked against any
mechanism, so existing sessions and every default path are unaffected.

#### Public API

```python
def generate_token(user_id: str, ttl_seconds: int = 3600) -> str: ...
def validate_token(token: str, *, use_session_exp: bool = False) -> tuple[bool, str, str]: ...
    # Returns (valid, user_id, reason)
    # use_session_exp=True for cookie-based access (validates against session_exp)
    # use_session_exp=False for URL click (validates against exp / link window)

def bind_token_peer(token: str, peer_key: str) -> None: ...
def check_token_peer(token: str, peer_key: str) -> tuple[bool, str]: ...
    # The session pin is keyed by a PEER KEY: "ip:<addr>" (the default address
    # pin, byte-for-byte the pre-peer behaviour) or "ts:node:<login>|<node>" / "ts:login:<login>" for a
    # daemon-verified tailnet peer (rfc-tailnet-dashboard-access §3). check
    # returns (ok, mismatch_reason); the reason names what the STORED pin was
    # bound to — "IP mismatch" for an ip: pin, "device identity mismatch" for a
    # node-scoped ts: pin, "peer identity mismatch" for a login-scoped one. In
    # the middleware, a ts:-pinned session checked by a request on which NO
    # peer resolved is reported as "tailnet identity unverified" instead —
    # this request could not establish who is behind the proxy, which is not
    # evidence the device changed.
def bind_token_ip(token: str, ip: str) -> None: ...
def check_token_ip(token: str, ip: str) -> bool: ...
    # Thin compat wrappers over the peer functions for plain address pins.

def mark_consumed(token: str) -> None: ...
def is_consumed(token: str) -> bool: ...
def try_consume(token: str) -> bool: ...
    # Atomically check-and-consume (prevents TOCTOU race).
    # NOT WIRED INTO THE MIDDLEWARE LINK PATH — see "Link re-exchange is
    # deliberately allowed" below. These are a working primitive with unit
    # coverage and no production caller; do not assume presenting a link twice
    # is refused because they exist.

def revoke_all_sessions() -> None: ...
    # Clears all nonces, IP bindings, and consumed tokens AND bumps the
    # persisted revocation-generation counter, so every outstanding cookie
    # (for all users) is rejected. The counter is authoritative over BOTH
    # cookie types: validate_token() AND validate_refresh_token() reject a
    # token whose embedded gen is stale, so the bump ends established access
    # cookies and refresh chains alike.

async def revoke_all_sessions_async() -> None: ...
    # The same revocation for the event loop; `kirocrew logout` (POST
    # /api/logout) awaits it. Only the counter write runs on a worker thread.

def revoke_access_cookie(token: str) -> bool: ...
    # Per-session revocation (CWE-613). Validates the token, then adds ITS nonce
    # to a persisted server-side denylist (token_revoked_nonces.json, mode 0600).
    # validate_token(use_session_exp=True) rejects any nonce on the denylist with
    # reason "session revoked". Called by POST /api/auth/logout so the caller's
    # own access cookie dies immediately — without the global generation bump
    # that revoke_all_sessions() applies. Returns False (no-op) for a malformed,
    # already-expired, or nonce-less token. Entries auto-evict 30 days past session_exp
    # (refresh_tokens.revocation_record_lapsed, shared with the refresh store's spent jtis,
    # revoked chains and peer bindings), so a wall clock set ahead and back cannot revive one
    # (a step ahead of more than 30 days still can).

def parse_duration(s: str) -> int | None: ...
    # Parses '<int>h' or '<int>m', caps at MAX_SESSION_TTL_SECS (20h)
```

#### Middleware Factory

```python
def token_auth_middleware(local_only: bool = True) -> Callable[..., Any]:
```

The `local_only` parameter is accepted for backward compatibility but does not control whether ordinary loopback requests authenticate. `token_auth_middleware()` requires a token on ordinary loopback routes (`test_loopback_requires_token`). An internal route can grant a loopback caller with a valid `X-Internal-Secret`; a mixed internal route without that secret follows its cookie-authentication branch.

Request flow:
1. Internal-path handling is separate: a loopback caller with a valid `X-Internal-Secret` is admitted, a mixed internal path can validate a cookie, and a strict internal path denies non-loopback callers. A loopback request to a strict path with no secret falls through to cookie auth, where a dashboard session (empty app claim) must also pass `require_owner_dashboard_request`, so only the owner's or a teammate's browser reaches it; an app token stays under its scope; ordinary loopback requests continue to the token gate (`token_auth_middleware`; `test_loopback_requires_token`). A mixed internal path's cookie branch, on loopback and off it, sets `auth_from_query_token` from the credential `_extract_and_validate_token` validated, as the main path does: true for a `?token=` link, false for the session cookie, including a cookie adopted after a failed link.
2. Bypass named non-secret routes: prefix routes `/assets/`, `/static/`, `/fonts/`, `/vendor/`, `/artifact-app/`, `/sandbox-doc/`, `/app-frame/`, and `/app-frame-fetch/` (an app frame and its fetch carry their own HMAC path token or capability header, see `apps/app_frame.py`); exact routes `/logo.png`, `/favicon.ico`, `/manifest.json`, `/sw.js`, `/pcm-worklet.js`, `/api/token/local`, `/api/shutdown`, `/api/logout`, `/api/logout/link`, `/api/theme/boot`, `/api/health`, `/api/live`, and `/api/ready`; anchored icon files; and method-scoped routes `GET`/`HEAD /apps/<name>/ui/*`, `POST /api/hooks/agent`, `POST /api/hooks/send` (`SEND_HOOK_PATH`: a webhook connection's token, checked in `admit_webhook_call`; every other method on the path stays behind the gate, since it also matches `/api/hooks/{hook_id}`), `GET /api/hooks/agent/status` (`AGENT_HOOK_STATUS_PATH`: the same webhook token, re-checked in `api_hooks_agent_status`), `POST /api/messaging/teams`, `POST /api/apps/<name>/token`, `POST /api/auth/refresh`, `POST /api/auth/logout`, and `POST /api/update/revalidate` (`UPDATE_REVALIDATE_PATH`: the CLI's post-update badge revalidate, which self-authenticates over loopback with `X-Local-Secret`, re-checked in `api_update_revalidate`), the four local authorization routes `GET /.well-known/oauth-authorization-server`, `GET /oauth/authorize`, `POST /oauth/token` and `POST /oauth/revoke` (`LOCAL_AUTH_*_PATH`: an app with no credential yet asks for a grant; each handler in `routes/local_authorization.py` admits only a direct loopback request and grants nothing until the owner answers on an Owner route), the embed page's `GET /embed`, its sign-in window `GET /embed/sign-in`, its confirm window `GET /embed/confirm`, their four files, `GET /embed/approval` and `POST /embed/session` (`EMBED_OPEN_METHODS`: a frame in an app's page carries no dashboard cookie; each handler in `crew_api_embed` admits only a direct local request, the POST only from the gateway's own origin and the read only with an embed credential; the sign-in and confirm windows are static pages that read nothing themselves; `POST /embed/sign-in`, which the sign-in window's script asks for a code at, stays behind the gate, since only the host owner signs the page in), `POST /v1/crew/approvals/{approval_id}/decision` when it carries an `X-Crew-Embed-Credential` header and neither `Authorization` nor `X-Internal-Secret` (`is_embed_decision_request`; `crew_api_embed_decision` verifies the credential; on all three embed routes a credential or code that is not valid UTF-8, a raw header byte or a lone surrogate in the JSON, is a wrong value: 401 and a `denied` SEL row), `GET /api/connections/oauth/callback` (`CREW_OAUTH_CALLBACK_PATH`: a vendor's redirect back to a DCR Connection sign-in, admitted in `crew_oauth_dcr.gateway_callback` only by a pending sign-in's `state`, single use, 600 s), and `POST /api/relay-viewer/token` (`RELAY_VIEWER_TOKEN_PATH`: the desktop app's relay access token mint, admitted in `api_relay_viewer_token` by loopback or the same-user unix socket, `X-Local-Secret` and a verified host process, like `/api/token/local`), and `GET /api/connected-computers/connect` (`CONNECTOR_CONNECT_PATH`, feature preview `connected_computers`: a connected computer's connector socket. Not in `_BYPASS_EXACT_METHODS`: `_exact_method_bypass` grants it only while the preview is on in the live configuration, so with it off, or before a configuration is loaded, the path meets this gate like any path, and an authenticated caller gets the router's 404 (`remote_routes.api_connector_connect`, registered for every method), exactly as on a gateway without the feature. With it on, `ws_route.api_connector_connect` refuses the upgrade while the Session Environments developer flag is off, when an `Origin` or an `Authorization` header is present, or when the named device is not active here; on the socket the gateway proves itself first, then the connector sends only the unsigned credential payload and a nonce-bound proof of possession, never the bearer signature. `connector_token.verify_auth` checks that proof in constant time against a locally reconstructed credential, then `connector_token.verify` checks the credential in full (signature, audience, gateway id, device record and its status, owner, credential generation, then expiry). Revocation is the device record's, never the dashboard's revocation generation or nonce denylist. Every subsequent frame in both directions, including ready and stop, has a session-key MAC and consecutive sequence number bound to both identities and nonces; tampering or replay closes the socket before dispatch. No dashboard cookie or token is read there, and the connector credential is accepted nowhere else: `validate_token` refuses a token whose `aud` is `CONNECTOR_AUDIENCE` (reason `connector credential`), so every cookie, link and app-token path and `POST /api/auth/logout` (`revoke_access_cookie`) refuse it, and a logout cannot revoke it or end sharing) (`_BYPASS_PREFIXES`, `_BYPASS_EXACT`, `_BYPASS_EXACT_METHODS`, and `token_auth_middleware()`). Every bypass on this list serves gateway-owned assets or a self-authenticating control route; none proxies foreign content. The `/browser-view` relay that once did (the retired CLI browser view, with its own path-token auth) was deleted with that view, and `test_browser_view_relay_paths_no_longer_bypass_auth` pins that its paths are gated like any other now ([browser module spec](browser.md)).

   **App backends mint through the local secret.** A running app backend can
   read `.local_secret` and every `run/gateway-<port>.secret` file, and
   `/api/token/local` admits it (basis `spawned-app`). The external Crew Tunnel
   app (registry `Crew Tunnels`, package `PdebieKiroCrewTunnelDist`) depends on
   both: it reads `run/gateway-<port>.secret`, falls back to `.local_secret`,
   mints an owner token and proxies the dashboard to a remote browser. Two
   tightenings broke it and were reverted: #38113 refused the mint to app
   backends (reverted by #40360), and #38182 bound empty stand-ins over the
   secret files in the backend's sandbox, so the tunnel sent an empty
   `X-Local-Secret` and every start failed with `token mint failed: 403
   Forbidden` (`invalid-secret` in the SEL). Do not hide the files from the
   running backend or refuse its mint until an app-scoped token path exists and
   Crew Tunnel has moved to it. The spawns that run app code BEFORE the backend
   starts (`npm install`, `pip install -r`, the interpreter probe, install and
   discovery probes) still mask the files through
   `sandbox.app_backend_secret_mask_targets()`, which also creates this
   gateway's listener files and `.local_secret` empty before a boot-time spawn
   so a helper an install leaves behind cannot read them once the gateway
   writes them; that mask stays.

   `/api/token/local` carries its own gate: loopback (or a same-principal unix
   peer), then `X-Local-Secret`, then the local-owner process check. Each
   refusal is a `403` with a machine-readable `code` matching its SEL
   `token.local` record's `resources`: `loopback_only` (`non-loopback`),
   `invalid_secret` (`invalid-secret`) and `member_owner_token_refused`
   (`unverified-owner-process`). The owner-process check answers with
   provenance, not a bare verdict (`member_memory_auth.local_owner_bootstrap_provenance`
   returns a `LocalOwnerProvenance`): when the caller is owned by an app backend
   this gateway spawned, the backend registry's name for that app
   (`apps.backend.spawned_backend_owner`) is consulted before the host-process
   leg, so an unsandboxed backend that would also pass as a host process is still
   attributed to its app. The success record's `resources` is
   `token-issued basis=<leg>` for a host process and
   `token-issued app=<name> basis=spawned-app` for an app backend; the response
   body is unchanged. `<leg>` names the host-process leg that admitted the caller:
   `linux-namespace-match`, `darwin-unsandboxed` or `win32-unverified` (Windows
   has no positive host-process check). The Linux leg compares the caller's user
   and mount namespaces with the gateway's; on a kernel with no user namespaces
   (no `/proc/self/ns/user`) it compares the mount namespace alone, under the
   same basis name. The basis is recorded, never minted into
   the token. The name is the registry key, which `apps.manifest.app_name_error`
   holds to kebab-case, so it can carry neither a space nor `=` and cannot forge a
   second field in the row. It is NOT a token claim: an `app`-scoped token is
   refused by `is_owner_dashboard_request`, so a claim would withdraw the
   capability the admission grants. Consulting the registry first changes what is
   recorded, never what is admitted; a registry that raises names no app and
   leaves the host-process leg to decide as before.

   **What the Windows leg admits.** Windows has no positive host-process check,
   so `win32-unverified` admits every caller whose process the gateway can
   identify: any process of the owner's account that holds the local secret
   (`.local_secret` or a `run/gateway-<port>.secret` file) is minted an owner
   token. That includes the shell of an agent on the default KAS harness, which
   runs unconfined on Windows and can read those files. None of these opt-in
   stops is on by default:

   - Turn on the built-in rule `credential-exfil-kirocrew-token` in Settings →
     Security. It is a command check on what an agent's shell runs, not a fence
     around the files.
   - Use a masked harness (OpenAI Codex, OpenCode or GitHub Copilot CLI): the
     Windows harness mask keeps the data folder's secrets, the local secret
     included, unreadable to it. The copy of the local secret that a script
     cron run puts in `%TEMP%` is unreadable to it too, unless its folder
     cannot be labelled; the gateway log then warns.
   - Declare `agent.sandbox_allow_unsandboxed_exec=false`. KAS chat is then
     refused on Windows, and MCP servers, app backends, script crons and hooks
     report a sandbox error: the setting refuses these spawns, it does not
     confine them.
   - Run Kiro Crew in a Linux VM, or in WSL 2 with Windows interop turned off
     for the distro
     ([windows-install](../../guides/windows-install.md#windows-interop-in-the-wsl-install)),
     where the Linux sandbox confines the agent and the Linux leg checks the
     caller.

   `POST /api/relay-viewer/browser-open` is an ordinary owner-only dashboard
   route: it answers only a URL, never the token, and refuses any request that
   is not straight from this machine. On loopback TCP the caller's
   pid comes from `platform_compat.get_tcp_peer_pid`, a scan of every process's
   descriptors, so it is resolved once per accepted connection: the answer is kept
   against that connection's transport with the process start id read beside it,
   and a later request on the same kept-alive connection reuses it while the pid
   still reports that start id. The pid must still hold the connection after its start
   id is read, and the start id is compared once more after the judgement. A new connection, or a changed start id, resolves
   again. The owner-process judgement itself still runs on every request. The
   process that was the connection's unique holder at its first request stays its
   caller for the connection's life: a later share of that socket (a fork without
   exec, a descriptor passed over a Unix socket) is the holder delegating, which it
   could equally do by handing over a minted token, and detecting it would take the
   full scan this lookup avoids.
3. Extract token from `?token=` query param or `mc_token_{port}` cookie
4. Validate signature + expiry (link window for query param, session_exp for cookie). The cookie (session) path also requires `kind=session` or a non-empty `app` claim, so a link presented as `mc_token_{port}` is refused (`validate_token_with_app`; `test_unclicked_login_link_is_refused_as_a_session_cookie`). An unexchanged `?token=` on an internal path gets the link rules — its click window and a live nonce — never its session lifetime (`test_link_on_an_internal_path_query_gets_link_rules_not_session_rules`). A client that mints at `/api/token/local` and presents the result as the cookie must first trade it for a session: one `GET /api/status?token=<link>` with redirects off, keeping the `mc_token_{port}` `Set-Cookie` value (`ssh_tunnel_manager` does this)
5. Check IP binding
6. On query-param use: mint a SEPARATE session token, bind it to the peer key, add the link token's own nonce to the persisted denylist so the link string can never be presented as a cookie, and set `mc_token_{port}` with `max_age` derived from `session_exp`
7. Log to SEL
8. Publish the Shared Crew actor (`shared_crew.identity.publish_actor`) under `request[ACTOR_REQUEST_KEY]`, after every decision above and before the handler, on each path that admits a request: the relay branch (right after `admit_relay_caller`), the internal-secret grant, both mixed-internal cookie branches and the main path. It is attribution only. It runs only for an admitted request, never raises (a failure publishes the Unknown principal), and its daemon lookup for a directly connected tailnet peer (`tailnet.resolve_direct_peer`) is not consulted by the pin or the allowlist, so it can neither admit nor refuse anything. Bypassed routes publish no actor and read as Unknown. Derivation rules are in [shared-crew.md](shared-crew.md) section 2.
9. Return 403 with JSON for `/api/*`, HTML for pages — **except** non-API `GET`/`HEAD` navigations, which are served the public SPA shell (see below)
   An `/api/` request with no session also gets a `hint` (`crew_api_errors.SESSION_HINT`): the path that answers without one and, for the operations the Crew API has where the gateway serves it, the owner's credential (the command names the gateway's port and is offered only for a gateway that listens on loopback, the one address it dials) and an installed app's own grant.
   The JSON `code` is `forbidden` for a refused token, with one exception: a `?token=` query link (not the cookie, not a Crew API bearer) that is not an app token, refused because its signature does not verify (`token_auth_tokens.INVALID_SIGNATURE_REASON`), answers `code: "invalid_signature"` (a Crew API path refuses a query token before this step). The status, `X-Auth-Required`, the `error` reason and the SEL row are unchanged, and a session cookie beside the link that authenticates still wins. The sign-in banner reads that code to tell a link another install signed, or one cut short, from one this gateway can re-mint (`test_token_auth_query_refusal_log.py`). For that code it also names the serving gateway by the first 8 characters of its gateway id when `/api/health` gives the browser one, so the reader can compare it with the id `kirocrew token` printed beside the URL ([cli](cli.md), Token Command Output Streams).

#### A change card's channel press

The owner presses Apply, Decline or Undo on a change card a Slack thread or a
Discord conversation shows
([messaging § Change cards in a channel](messaging.md#change-cards-in-a-channel)).
The gateway turns the press into one request to its own loopback listener, the
owner's decision on the card, `POST /v1/crew/owner/cards/{card_id}/decision`
(`change_card_channel_press.press`), carrying a press token in `X-Card-Press`.
That header is decided by its own arm, the first one after the relay arm in
`_token_flow` (`change_card_press_gate`), and by nothing else: a request that
carries it is admitted only when every check holds, and refused `403
card_press_refused` with a `denied` SEL row (`change_card.channel_press`)
otherwise. It never falls through to another credential.

- The request came over loopback TCP, not the agent socket, with no forwarding
  header, and carries no `X-Internal-Secret`.
- It is a `POST` that the router matched to the decision route, for the card its
  `X-Card-Id` names. `X-Card-Revision` and `X-Card-Step` are ASCII digits
  (`str.isdigit` alone also passes a superscript or another script's digit,
  which `int` then refuses), else the request is refused as malformed.
- The token is one this process minted and still holds
  (`change_card_press_token.check`). A token is a random nonce; the gateway keeps
  the request it was minted for beside it (the card id, revision, op, step,
  method, path, the body's SHA-256, the owner's press it was minted for and a
  60 s expiry), at most 256 at a time, and the first check pops it and compares
  every field. Nothing outside the gateway's memory can make or read one, so it
  carries no signature: a token answers once, in this process, and not after a
  restart.

A verified press is the machine owner: the arm publishes `request["user"]` as the
owner id (`local-app` when none is set), `request["app"] = ""`,
`is_dashboard_user`, an empty `auth_token`, and the grant under
`request["card_press"]`, then the Shared Crew actor, as the cookie arm does. Its
`allowed` SEL row names the press (`presser=slack:<user id>` or
`discord:<user id>`). The
decision route's own owner gate (`owner_route`, `_host_owner_twin`) and every
later middleware judge it as the owner's own decision; the route runs each plan
step in process through `change_card_middleware`, and a step does not inherit the
`X-Card-Press` header (`crew_api_owner_cards._DROPPED_HEADERS`).

This adds a credential and tightens none, so no client outside this repository
changes: a token is minted only by the gateway, for its own listener.
Pinned by `test_change_card_press_token.py` (replay, another step, card, revision,
op, method or path, an expired token, an edited body, a token this process never
minted or no longer holds, a non-ASCII-digit card header, the internal secret, a
non-loopback peer, another route), `test_change_card_channel_slack.py` and
`test_change_card_channel_discord.py`.

#### Crew API paths: the `Authorization` header

On a Crew API path (every `/v1/` path except the frozen `POST /v1/chat/completions`;
`crew_api_errors.is_crew_api_path`) step 3 reads the credential differently
(`dashboard/crew_api_auth.py`):

1. A `?token=` in the URL is refused with a 401 before anything is validated, valid
   or not and whatever else the request carries. A URL is kept in access logs, shell
   history and proxies, so a credential must not travel in one.
2. An `Authorization: Bearer` header, when the request sends one, is the credential. It is
   judged by `crew_api_auth.verify_bearer`, the one place a bearer credential is
   verified. Today it accepts what the session cookie carries: a token this gateway
   signed with `kind=session` (or an app token), checked for signature, `session_exp`,
   the revocation counter and the logout list. A sign-in link is refused as not a
   session. A `Bearer` header with no credential is refused, and a cookie sent
   beside a refused header is not read.
3. With no `Bearer` header the session cookie is read as on any other path, which
   is how the dashboard's own page calls `/v1/crew/owner/bots`. A header of another
   scheme (`Basic`, which a proxy in front of the dashboard may add) is no
   credential here and is not read.
4. A bearer that is not a session is then asked whether it is an **app credential**:
   the access token local authorization issued for a grant the owner approved
   (`crew_api_auth.judge_app_credential`, which calls `LocalAuthorization.verify`:
   signature, expiry, and a grant that is still active and names the same
   `client_id`). The order of the checks is the credential's kind, its validity, where
   the request came from, then the tier:
   - One that does not verify is not an app credential and gets the 401 of step 2,
     with two exceptions, both only for a token this gateway signed and only on a
     request that came straight from this machine
     (`LocalAuthorization.refused_as`). One past its expiry is `401 invalid_token`
     with the message "The access token has expired.". One still in date whose
     grant's record says revoked is `401 token_revoked`. The signature is checked
     first and the expiry second, and the grant record is read only after both, so
     a token with any other signature gets the 401 of step 2, byte for byte. So
     does a token in date whose grant has no record, or whose record cannot be
     read. Each of the two
     writes one `crew_api.app_credential` row (`denied`, `token-expired` or
     `token-revoked`). The `WWW-Authenticate` challenge is the same on every 401.
   - A verified one that did not come straight from this machine (a forwarding header,
     a peer that is not loopback, or a request the relay delivered) gets that same
     401, byte for byte: only the audit row says why. Local authorization issues the
     credential to a program on this machine, and its four routes answer only such a
     request.
   - An entry grant's token (`LocalCredential.kind` `entry`, see "Entry grants" below)
     is the one exception to the line above: it is honoured only on a request that
     arrived on the entry port, and is answered that same 401 anywhere else, the
     gateway's own port included (`crew_api_auth._wrong_path`, audit `not-entry-port`).
     Pinned by `test_crew_api_entry_grants.py`
     (`test_an_entry_token_is_401_off_the_entry_port`,
     `test_a_local_grant_token_stays_401_through_the_entry_port`,
     `test_an_installed_apps_token_stays_401_through_the_entry_port`).
   - The owner's own remote credential (`kind` `owner_remote`, see "Remote owner
     credential" below) follows the entry grant's rule for the port. It is not an app
     credential: `crew_api_owner_remote.refusal_for` judges it by its own route list,
     in place of the table below.
   - A verified one from this machine is a known caller, and the answer comes from
     the row of the route it matched in `crew_api_scopes.ROUTES`. The table has one
     row per operation of the Crew API spec, keyed by method and path pattern: the
     API tier (`api_tier`, Public or Owner), the scopes of which any one is enough,
     and the entitlements the operation names. `test_crew_api_scopes.py` holds the
     whole table equal to `x-crew-tier`, `x-crew-scope` and `x-crew-entitlement` in
     `crew-public.yaml` and `crew-owner.yaml`. `crew_api_scopes.refusal_for` reads it in
     this order, and the first that applies is the answer:

     | Case | Answer | Audit `error` |
     |---|---|---|
     | The pattern is in `OWNER_ONLY_PUBLIC_ROUTES` and no key of `APP_SERVED_ROUTES` names it (`app_owner_only_routes()`): read before the table, whatever the row says | `403 owner_only` | `owner_only` |
     | No row: a path with no route, or a route the spec does not have | `403 owner_only` | `owner_only:no-row` |
     | The row's tier is Owner | `403 owner_only` | `owner_only` |
     | The row names an entitlement the credential lacks (`LocalCredential.entitlements`: those both the token's `ent` and the grant's record hold; `LocalCredential.kind` and `.app` are the grant record's, never a claim) | `403 entitlement_required`; the body's `entitlement` is the first one the spec lists that the credential lacks | `entitlement_required` |
     | The row's scope is `embed` | `403 approval_requires_first_party` | `approval_requires_first_party` |
     | The credential holds none of the row's scopes | `403 insufficient_scope`, the message names them | `insufficient_scope` |
     | The row admits it (its scope is `any`, or the credential holds one) and the route is not in `APP_SERVED_ROUTES` | `403 owner_only` | `owner_only:no-app-route` |
     | The row admits it, the route is in `APP_SERVED_ROUTES`, the grant is paused (`LocalCredential.paused`) and the route is not in `PAUSED_SERVED_ROUTES` | `403 grant_paused` | `grant_paused` |
     | The row admits it, the route is in `APP_SERVED_ROUTES` and not in `OWN_LIMIT_ROUTES` (the Bot wake, which keeps its own limits), and the grant's requests let in during the last 60 seconds already number its `request_limit` (`REQUESTS_PER_MINUTE`, 600, or the lower number the owner set) | `429 rate_limited` with `Retry-After` and `retry_after`, the seconds until fewer than that number of them are under 60 seconds old | `rate_limited` |
     | The row admits it and the route is in `APP_SERVED_ROUTES` | The request goes to the handler | none; the row's `outcome` is `allowed` |

     Only an `owner_only` answer carries `X-Auth-Required: true`: signing in again
     cures no missing scope, entitlement or pause.

     A paused grant's token verifies: `LocalAuthorization.verify` answers it with
     `paused` set, and its refresh token still rotates. So every check above it runs
     as for an active grant, the 401s of a forged, expired or revoked token included,
     and `grant_paused` is the last refusal, before any handler reads the path: the
     answer is the same whichever resource the request names. A route that joins
     `APP_SERVED_ROUTES` is covered without a change of its own;
     `test_crew_api_grant_pause_auth.py` walks the set. `PAUSED_SERVED_ROUTES` holds
     `GET /v1/crew/grant` alone, so the app can read why it stopped.

     Each request let in is counted for its grant (`crew_api_auth._spend_request`), once:
     `recheck_app_credential`, which judges the same request again after a body read, is
     not counted again. The counts are in memory, so a restart clears them; the owner's
     requests never reach this check. The owner lowers one grant's number with
     `rate_limit_per_minute` on `PATCH /v1/crew/owner/grants/{grant_id}`, from 1 to 600;
     local authorization keeps it on the grant's record, and `verify` puts it on the
     credential, so it holds from the next request. `GET /v1/crew/capabilities` reports the
     grant's number to an app as `limits.rate_limit_per_minute`, and `GET /v1/crew/grant`
     and `GET /v1/crew/owner/grants` as `rate_limit_per_minute`.
     `test_crew_api_request_limit.py` holds it.

     `crew_api_auth.APP_SERVED_ROUTES` lists the routes that serve an app credential,
     by their key in the table. It holds `POST /v1/responses`
     (`crew_api_responses`), which runs a turn for a credential that holds
     `responses:write` and `bots:chat`, with a Bot its grant may run a turn with
     (`crew_api_grant_turn.admit`): without `bots:chat` the answer is
     `403 insufficient_scope`, a Bot outside the grant is `404 model_not_found` as
     a name nobody has, and a roster or grant record that cannot be read is
     `503 instance_unavailable`. It holds `GET /v1/models`, which lists those same
     Bots to an app credential and none without `bots:chat`. The app list comes
     only from `models_for_grant`; it reads no owner catalog. It also holds
     `GET /v1/crew/grant`
     (`crew_api_grant_self`), which answers an app credential with the grant it
     was issued for and no other, and `GET /v1/crew/info` and
     `GET /v1/crew/capabilities` (`crew_api_instance`), which answer it with the
     instance and with what its grant can use, and `GET /v1/crew/bots`
     (`crew_api_bots`), which lists the Bots of its grant to a credential that
     holds `bots:read` or `bots:chat`, and `GET /v1/crew/bots/{bot_id}/goals`
     and `GET /v1/crew/bots/{bot_id}/reports` (`crew_api_bot_goals`), which read
     one of those Bots for a credential that holds `bots:read`, and
     `POST /v1/crew/bots/{bot_id}/wake` (`crew_api_bot_wake`), which wakes a Bot
     of its grant's range with a ref alone for a credential that holds
     `bots:wake`, and
     `GET /v1/crew/chats` (`crew_api_chats`), which lists the user's chats as
     metadata to a credential that holds `chats:list`, and
     `POST /v1/crew/knowledge/search` (`crew_api_knowledge`), which searches the
     user's knowledge library for a credential that holds the entitlement
     `knowledge.read` and the scope `knowledge:read`, and
     `POST /v1/crew/notifications` (`crew_api_notifications`), which puts a note in
     the user's bell, labelled with the app's consented name, for a credential that
     holds the entitlement `notifications.send` and the scope `notifications:send`, and
     `POST /v1/files` and `DELETE /v1/files/{file_id}` (`crew_api_files`), which keep
     an image or a text file for its own grant and delete one its own grant uploaded,
     for a credential that holds `responses:write`, any other file being
     `404 not_found`, and
     the four `/v1/crew/workflows/runs` operations (`crew_api_workflows`), which list,
     start, read and cancel saved-workflow runs for a credential that holds the
     entitlement `workflows.run` and the scope `workflows:run`: it starts only a saved
     workflow whose current revision the owner allowed for apps and sees only the runs
     of its own grant, and
     `POST /v1/crew/memory/recall` (`crew_api_memory`), which searches the user's
     Global memory for a credential that holds the entitlements `memory.read` and
     `memory.global`, the scope `memory:read` and the grant's Global memory switch, and
     the five schedule routes, `GET` and `POST /v1/crew/schedules`, `PATCH` and
     `DELETE /v1/crew/schedules/{schedule_id}` and its `/run` (`crew_api_schedules`),
     which list, create, change, delete and run the schedules of its own grant for a
     credential that holds the entitlement `schedules.manage` and the scope
     `schedules:manage`, and
     `POST /v1/crew/artifacts`, `GET /v1/crew/artifacts` and
     `GET /v1/crew/artifacts/{artifact_id}` (`crew_api_artifacts`), which create,
     list and read the artifacts of its own grant for a credential that holds
     `artifacts:write` or `artifacts:read`, and `PATCH` and `DELETE` of one
     artifact and its `/versions` (`crew_api_artifact_changes`) and `GET` and
     `POST` of its `/comments` (`crew_api_artifact_comments`), on the same
     terms, and `GET /v1/responses/{response_id}` and its `/input_items`
     (`crew_api_response_reads`), which read back a turn its own grant started
     for a credential that holds `conversations:read` or `responses:write`
     (the items: `conversations:read`), any other turn being `404 not_found`,
     `POST /v1/responses/{response_id}/cancel` (`crew_api_response_cancel`), which
     stops a turn its own grant started for a credential that holds
     `responses:write`, any other turn being `404 not_found` and left running,
     `GET /v1/crew/approvals` and `GET /v1/crew/approvals/{approval_id}`
     (`crew_api_public_approvals`), which read the tool approvals of the turns its
     own grant started for a credential that holds `conversations:read`, without
     the call's reason and title, any other approval being unlisted and
     `404 not_found`,
     `GET /v1/crew/events` (`crew_api_events`), which reads the event stream of a
     conversation its own grant opened for a credential that holds
     `conversations:read`, any other conversation being `404 not_found`, and
     its own grant's instance stream for a credential that holds `chats:list`
     (`chat.turn.completed` for the chats its chat list shows,
     `crew_api_chat_turn_events`, and `chat.created`, `chat.updated`,
     `chat.closed` and `chat.turn.started` for the same chats,
     `crew_api_chat_list_events`), `bots:wake` (`bot.turn.completed` for its
     own wakes, `crew_api_bot_wake`) or `conversations:read`
     (`response.completed`, `response.failed`, `response.incomplete` and
     `response.cancelled` for its own background turns,
     `crew_api_response_background`), `403 insufficient_scope` without any of
     them, and `403 owner_only` for a chat's own stream (`?chat=`,
     `crew_api_chat_events`), which serves the machine owner alone; the
     credential is judged again
     (`app_credential_refusal_for`) while its stream or its wait is open (a
     revoke also removes the grant's instance stream, which wakes them; a
     conversation or instance read ends as well when the credential lost a
     scope that gave it its events), and
     the six conversation routes (`crew_api_conversations`,
     `crew_api_conversation_lists`), which create, update and delete a
     conversation of its own grant for a credential that holds `responses:write`
     and list and read one for a credential that holds `conversations:read`, any
     other conversation being `404 not_found`. This is the one
     point where token auth lets an app credential through: it publishes the actor
     and calls the handler, and runs none of the later steps, which judge a session
     (the peer pin, the link exchange, the installed-app allowlist). A route joins
     the list in the change that makes its handler call
     `crew_api_scopes.require_scope` first, with its own route's key, so a route
     registered under the wrong row is refused. `crew_api_owner.owner_route` makes
     that call for a route that passes it `app_route`. It decides from what token auth set
     on the request and never from what is absent: a verified app credential
     (`request["crew_api_credential"]`) is judged by the table; a first-party
     session (`request["is_dashboard_user"] is True` with `request["app"] == ""`)
     passes to the route's own gate; any other request, one with neither marker
     included, is `403 owner_only`. After reading a GitHub command's body,
     `crew_api_github_commands` calls `recheck_app_credential` to reuse token auth's
     judgement of grant state, pause, expiry, App availability, preview, scope and
     entitlement with one bearer verification, then checks installed kind and the
     admitted App identity on that same credential before running the command.

     The owner can take access away while a request is open, so `owner_route`
     judges an app's credential again by the route's own row
     (`crew_api_auth.route_refusal_now`; any one of the row's scopes is still
     enough). An app route it serves is judged once its body is read, before the handler
     can change anything (`POST /v1/files`, which reads its body part by part,
     asks for itself). A token that ran out while the body came refuses a change there,
     and not a route that only reads. Two changes are judged again under the lock they wait
     for (`POST /v1/crew/schedules`, `DELETE /v1/crew/artifacts/{artifact_id}`), and a
     change that takes an `Idempotency-Key` just before its work, once it holds the key it
     was sent with (`crew_api_idempotency.run_once`), there by the Bot the route already asked for too,
     so a keyed wake, turn or schedule for a Bot taken away meanwhile is not counted, not
     started and keeps no result; one that
     reads no body and waits for nothing is judged when it arrives.

     The answer is judged once more before it leaves (`crew_api_owner.judged_answer`),
     where a token that merely ran out meanwhile refuses nothing
     (`GET /v1/crew/events` also judges itself, and there it still does). For a route that only
     reads (`crew_api_auth.only_reads`: `GET`, memory recall and knowledge search) that
     is every answer, a failure included, since a failure tells what exists. For a
     change it is a 4xx alone: nothing was changed, so the refusal in its place hides no
     change. A change that was made is answered as made, never as a refusal, so the app
     does not repeat it. A change's 5xx is not judged: it is a fixed sentence with
     nothing read in it, and the change may have been made. Five answers of a change
     leave content out when the app may no longer read it: a turn's and a turn cancel's
     output and the text of its error (`crew_api_turn_withdrawal`,
     `crew_api_response_cancel`), and the output of a `gh` command, which also takes that
     the App may still make this very call (`crew_api_github_commands`), and the error text
     of a workflow run cancelled because its app lost access while it started
     (`crew_api_workflows`), and the result and error text of the run a workflow cancel
     answers with (`crew_api_workflows`). A workflow start is judged a last time right before its run
     starts, after the context capture, the Shared Crew admission and the key's write: an app
     that lost access by then starts nothing, gives the admitted slot back, is answered as its
     next start would be and keeps nothing under its key. A workflow start whose grant record cannot be read
     starts nothing: it is `503 instance_unavailable`, or the credential's own
     `401 invalid_token` when the judgement that follows cannot read it either.
     Once the run is registered, a grant record that cannot be read or a start that
     cannot be recorded cancels the run, and the start is answered 202 with it, so its
     `Idempotency-Key` keeps that run.
     The kept result a retried `Idempotency-Key` gets is judged as it leaves too, by the
     route's row and the check the route left on the request: after its audit row is
     written (`crew_api_idempotency._replayed`). A streamed turn is judged that way as it
     starts, and by its two scopes before each write (`crew_api_response_reads.replay_turn`). A refusal leaves the result kept, so the same
     key answers it once access is back.

     A route that needs more than its row, a Bot, a folder, a switch or an entitlement
     of the grant, leaves that check on the request (`crew_api_scopes.LAST_CHECK_KEY`),
     and `judged_answer` asks it last, of every answer it judges. So a Bot's goals and reports (`crew_api_bot_goals`)
     answer a Bot taken away meanwhile as one never given, a refused `after` and a failed
     read included; memory recall (`crew_api_memory`) does the same with its switch; and a
     4xx of a turn, a schedule create, a schedule run or a wake that came after the Bot
     was admitted is the Bot's refusal when the Bot was taken away since
     (`crew_api_turn_withdrawal.admitted`, `crew_api_schedules`, `crew_api_bot_wake`). The
     same holds for the work folder of a turn (`crew_api_turn_withdrawal.judged_as`) and
     of a conversation create (`crew_api_conversations._folder_refusal`), for the members
     grant of a Bot create (`crew_api_bot_create._app_refused_now`), for a refused `gh`
     command (`crew_api_github_commands`), and for
     `schedules.manage` where `schedules:manage` alone reads a turn
     (`crew_api_response_reads._refusal_of`). A `gh` call is judged again by the reads
     that let it in (`GithubCliSDK._admit`): the App's enable, the declared and approved
     command, the arguments, the listed hosts and the approved branch prefix. A prefix
     that changed since leaves the ownership unverified, as no pull request is read again.
     A write held to the App's own pull requests is judged that way, and by its credential
     (`crew_api_auth.credential_holds`), after the gateway's own read of the pull request
     too: it is not sent when either went during that read. Each time an update of the App in
     flight is waited out, so it hides neither a command's output nor why it was refused.
     An event read asks last for the scopes its stream uses (`crew_api_events._judged`).
     Each such later refusal, a Bot or a command taken away included, writes one `denied`
     row; the gh code's own row for a write it did not send stands beside it. A Bot or a
     folder that reads as gone because the grant was paused or lost a scope is answered as
     that pause or scope (`crew_api_auth.refused_again`). A grant record that cannot be read
     at such a later check (the Bot lists, `GET /v1/crew/grant`, a wake's or a goal's Bot
     check) is `503 instance_unavailable` through the same exit, or the plain 401 when the
     credential itself cannot be checked then either, with its one `denied` row.
     A later check asks first what the credential lacks and then whether the grant is paused,
     in the order of the table above, so an open request and a new one get the same answer.
     As in `judged_answer`, a token that was valid when the request came in and merely ran
     out meanwhile does not change the refusal such an exit already gives: the exit is a
     refusal either way, so it gives nothing more. A change still refuses a token that ran
     out while its body came, as above, and a token already expired on arrival is the 401 of
     step 4.

     While an update of an installed App is in flight its approval reads as empty, and
     `judged_answer` waits it out, up to about 5 seconds (`UNSETTLED_TRIES` times
     `UNSETTLED_PAUSE_SECS`, `crew_api_response_background`). The three lists of the grant's
     Bots (`GET /v1/crew/bots`, `GET /v1/models`, `GET /v1/crew/capabilities`;
     `crew_api_owner._BOT_LISTS`) are read again after the judgement, and judged again
     when they or the grant changed, until two reads in a row are the same but for whether
     a Bot is busy, and the grant's record is too: a pause during the second read is
     refused. The answer, a page's cursor
     and `has_more` included, is the list as it was when the credential was judged. A route
     whose row asks for no scope (`GET /v1/crew/capabilities`,
     `GET /v1/models`, `GET /v1/crew/grant`) does not wait: during the update it can state
     the App's scopes and Bots as empty.

     A live turn's stream, the `stream=true` read of a turn and the events stream judge before each of their writes.
     `test_crew_api_open_request_scopes.py` asks what the wrapper judges, the body and the
     answer, for every row an app can call. A route served without
     `owner_route` judges itself.

     `GET /v1/crew/bots` makes its page again without a Bot taken away while the page's
     files were read, so the page, `has_more` included, is that of a list that never held
     it. An `after` that is not an id of the caller's list is one and the same
     `400 invalid_request`, whether it names a Bot taken away, one that never existed or
     one the caller was not given; the message tells the client to read the list again
     from the first page.

     This table is not `route_access.ROUTES`, which labels every gateway route with
     an action name and a stability tier and is read by no request.

   Before either answer, token auth publishes the caller on the request: `request["user"]`
   is `app:<grant id>`, `request["app"]` is `local-grant:<grant id>` and
   `request["is_dashboard_user"]` is `False`. Both values are built from the grant id
   the gateway made. An installed app's name holds no `:`, so neither can be one, and
   any non-empty `request["app"]` fails every owner gate. A session whose owner is that
   `local-grant:<grant id>` claim is the grant's (`crew_api_app_turn.grant_of`); no route
   creates one yet. Its turn is run as a Dashboard card's turn is (`_card_origin`, see
   `common/injected-messages.md`), so a tool call takes no auto-approval from session
   trust, trust-reads, a trusted pattern or YOLO and reaches the approval prompt. The
   session is not seeded with a Bot's Profile Permissions (`crewmate_approval.seed_for_turn`),
   stores an empty session approval policy, and waits for an approval for the attended
   window (`approval_timeout_for`), since its owner answers from another client. Like an
   installed app's session, it is refused a turn that would run as a Bot
   (`chat_turn.app_agent_binding`). The approval prompt sees only the calls the engine
   asks about, and an agent spec can pre-approve a tool on the engine's side
   (`allowedTools`, a server's `autoApprove`, `toolsSettings` grants, a `permissions`
   block). So the grant's session starts only where Kiro Crew can keep the engine from
   running a tool unasked (`crew_api_grant_engine`). The turn binds its session key
   before the claim. On KAS, where Kiro Crew projects the spec for each session
   (`acp.harness.kas`), the finished batch of a bound key loses every `allow` rule and
   every record of what Kiro Crew answers by itself, and gains an unscoped `ask` on
   every tool capability (each one KAS's `all` stands for), on the session's
   agent and on each agent its sub-agent tool may name, an entry with no `permissions`
   included. No rule is not "every call asks": a KAS default, a saved session answer or
   a user-scope rule can decide a call without a request, and an explicit `ask`
   outranks all three. A batch
   that would still decide a call by itself refuses the session. The spec is not
   rewritten: the agent
   keeps its name, tools, servers and hooks. No pre-approval is kept, a read-only one
   included. What the spec refuses stays: a `deny` or `ask` rule, its deny lists, and
   the lists a `denyByDefault` shell and a `fallbackAction: "deny"` write tool refuse
   everything outside of. The session is asked for on KAS by name
   (`_slot_backend_allocation_kwargs`), so its claim is never a pooled session, whose
   agents were sent before any key was bound. The turn is refused, before the claim and again on
   the session it claimed, on any engine other than KAS, on a session that was started
   before its key was bound, and while a permission rule file the engine reads by
   itself (`permissions.yaml` or `permissions.json` under `<kiro home>/settings` or a
   `<kiro home>/workspace-roots` folder) holds an `allow` rule or cannot be read: Kiro
   Crew cannot change such a rule for one session.

   What the grant records decides what such a session may do with a Bot
   (`local_authorization`). An owner's answer that names no scope gives every scope
   asked for except `bots:chat`, which is given only by name. A grant given
   `bots:chat` keeps the terms it was given under (`bots_chat_terms`,
   `BOTS_CHAT_TERMS`) and a memory setting (`read`, `read_write` or `none`; `read`
   when the answer names none); `bots_a_turn_may_run` gives a Bot only to a grant that
   holds the scope and those terms, so a grant recorded without them runs none until
   the owner agrees again. Before answering, the owner reads what `bots:chat` means
   in the request's `scope_notices` (`BOTS_CHAT_NOTICE`).

   A tool call the session's agent makes reaches the gateway as an internal request
   whose `request["app"]` is the same claim (`derive_caller_app`). Two routes read it
   (`crew_api_app_turn`): `POST /api/knowledge/agent-document` answers 403
   `grant_memory_read_only` unless the grant's memory setting is `read_write`, and
   `POST /api/send-message` answers 403 `grant_message_target_refused` when the send
   names a channel, a person, another session, a channel transport or a cron's
   `caller_session`, before any leg delivers it, so a message reaches the owner's
   notification only. Each refusal writes one `denied` SEL event whose resources name
   the grant id and the refusal code, never the message or the document.
   `memory_setting` answers `none` for a grant that is revoked, expired or unknown,
   so such a grant's session adds no document.

   `POST /v1/responses` creates a grant's session for each turn an app credential
   starts. Its slot is keyed `resp-g-<id>` (`GRANT_SLOT_PREFIX`), its owner is the
   grant's claim, and its memory mode is the one `session_memory_mode` names for the
   grant's memory setting (`read`: incognito, `none`: temporary, `read_write`: an
   ordinary session). Turn admission runs it as a Bot only when
   `crew_api_app_turn.runs_listed_bot` says the grant may run that Bot now and, where
   the session has an execution record, the record holds that Bot's member id. Every
   other selection, including a template, agent or no selection, is refused before
   a memory store is attached or an execution record is written. An installed app's
   session still may run a template but never a Bot. For a key of that shape
   whose slot is gone, `derive_caller_app` answers `local-grant:gone`, so a late call
   is refused as an app's and never read as the person's. The sub-agent gate refuses
   such a turn as it refuses a card's (`subagent_manager/admission/gate.py`).

   The turn's conversation and its kept record belong to the grant
   (`crew_api_conversations.Caller`, `created_by_grant`): the owner and every other
   grant read them as absent, and a running turn is named by `previous_response_id`
   only by the caller that started it. The response reads, the cancel and the
   conversation routes serve an app only what its own grant made. A grant's request too large to be kept is `413 payload_too_large`,
   because a turn that is not kept is not among the running turns a revocation
   stops. The turn's `crew_api.responses.create` audit row names the grant and the
   Bot's member id and never the request's text. A tool approval the turn raises is
   read and answered on the Owner approval routes, where `client_id` is the grant's
   claim; the public approval routes do not list it. The record on disk holds no
   `client_id`, so after a gateway restart the approval reads `client_id: null` and
   stays the owner's alone. The turn is charged to the grant's own budget key in
   fair admission (`shared_crew.identity.app_principal`), not to the owner's.

   A grant that ends stops the turns it runs: the owner's revoke stops them by the
   grant's id (`stop_turns_of_grant`), and `POST /oauth/revoke` and a refused
   `POST /oauth/token` (a code or a rotated-out refresh token that came back) stop
   the turns of every grant that no longer works (`stop_turns_of_ended_grants`,
   `LocalAuthorization.works_now`). A `background: true` turn is also stopped at once
   when the owner takes its Bot, a scope it needs or the work folder it runs in from a
   grant that still works, or deletes the Bot, and every 5 minutes its lease asks the
   same (`crew_api_grant_turn.may_continue`), which stops one whose grant ran out. While a turn's session compacts, a cooperative
   stop is declined, so this stop, and a pause's, is forced then (`_stop_grant_turn`):
   the compaction is cancelled and that one request's session restarts, its agent
   keeping only a recent excerpt of the conversation, as after the owner's forced Stop.
   The `client_id` is the calling
   program's own choice: it is written to the audit row only, as printable ASCII of at
   most 64 characters, and never becomes part of an identity. Each refusal writes one
   `crew_api.app_credential` row (`denied`, with `not-direct-local` or the audit
   `error` of the table above);
   the credential itself is never logged. This is the only place an app credential is
   recognised, and it sits inside the bearer branch, which only a Crew API path
   enters: on `/api/*`, the WebSocket and the frozen `POST /v1/chat/completions`
   the header is not read, so the credential opens nothing there.

Every 401 on a Crew API path ends its message with one fixed sentence,
`crew_api_errors.CREDENTIAL_HINT`: on this machine, `kirocrew token --bearer`
prints a credential for the owner. It names no port and no value and is the same
for every caller.

A bearer request then runs the same checks as a cookie request: forwarded-peer
resolution with its allowlist denials (`tailnet login not allowed` for a login outside
`allowed_logins`, and for an unattributed forwarded peer while the allowlist is
unreadable) and the Shared Crew `forwarded_peer_refusal`, the peer-pin check, the
app-scope check, the audit row and actor publication. A non-empty `Bearer` header on a
Crew API path counts as a presented credential for the forwarded-peer gate, as `?token=`
and the `mc_token_`/`mc_refresh_` cookies do, so a request with no credential still
resolves no identity. On the direct tailnet listener an app token in a Crew API bearer
runs the token flow, as an app token in the cookie does, so the app keeps its scope.
Every token auth branch reads the bearer through `crew_api_auth.crew_api_bearer`. A
bearer request is never exchanged, and no cookie is set on its response. `/api/*`
routes do not read the `Authorization` header.

A reverse proxy in front of the gateway that adds its own `Authorization: Bearer`
header to every request breaks the dashboard's cookie call to `/v1/crew/owner/bots`:
the proxy's header is the credential, it fails verification, and the cookie sent
beside it is not read. Only a header of another scheme steps aside for the cookie.
Pinned by `test_crew_api_bearer.py` and, for the direct listener,
`test_shared_crew_tailnet_direct.py`.

A client with no cookie jar gets a session from `GET /api/token/local?kind=session`
(`kirocrew token --bearer`). The parameter changes the token's kind: the three
gates of that route (loopback or a same-principal unix peer, `X-Local-Secret`, the
local-owner process check) are the same, the lifetime is the same `ttl`, and the
token is never registered as a link, so it is refused in a `?token=`
(`test_local_token_session_kind.py`). One caller passes those gates and is still
refused this kind: a process the provenance check attributes to an app backend
gets `403` with `code: session_kind_refused_for_app`, a `denied` SEL row
(`session-kind-app-backend app=<name>`), and no token is signed. Its link mint is
unchanged. A host process could already get that session by opening its link once
and reading the cookie. Only a credential presented as a
Crew API bearer takes a first-use pin: on its first authenticated request,
`_check_pin(..., bearer=True)` binds an unbound bearer through `bind_token_peer` to
the same peer key as a link exchange, the verified tailnet identity or
`ip:<request.remote>`; a direct request from either loopback address is keyed
`ip:127.0.0.1` (see *Entry port*). The pin expires at the token's signed
`session_exp`; another peer is refused with the same error as for an exchanged
cookie. An app credential sent as a bearer is pinned only to a verified peer and
otherwise keeps its existing address semantics. A session presented as a cookie,
including cookie fallback and mixed internal routes, is unchanged: an unbound cookie
is re-pinned only to a verified peer and otherwise stays unbound, so it keeps
roaming after a gateway restart empties the in-memory bindings
(`test_local_session_cookie_first_use_stays_unbound`).

A Public route served through the owner gate (`/v1/models`, `/v1/responses`, `/v1/responses/{response_id}`, `/v1/responses/{response_id}/input_items`, `/v1/responses/{response_id}/cancel`, `/v1/conversations`, `/v1/conversations/{conversation_id}`, `/v1/conversations/{conversation_id}/items`, `/v1/crew/events`, `/v1/crew/approvals`, `/v1/crew/approvals/{approval_id}`, `/v1/crew/capabilities`, `/v1/crew/info`) registers through
`crew_api_owner.owner_route`, the gate the Owner tier uses. `crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES`
maps each such path to its audit operation; the route passes that
operation to `owner_route`, and the app-scope refusal reads the same map. The map names a
path once, and every method of a path it names is refused to an app: the list, the update
and the delete of a conversation share their paths with the create and the read, and name
their own audit operations in the handlers' modules. The map is keyed
by route pattern, so the app-scope refusal looks up the pattern the request matched
(`crew_api_scopes.route_key`) as well as the path: an installed app's token on
`/v1/responses/resp_<id>` is the same `403 owner_only`, and a path that matched no route is
judged by the path alone (`test_app_scope_finds_a_templated_public_owner_route_by_its_pattern`). `GET /v1/models`
also passes `app_route`, so a verified app credential from local authorization is
judged by the route's row in place of the owner gate. The app is served an empty
list until a route lets an app run a Bot in its grant or an agent;
`models_for_grant` builds that list without reading the owner's catalog.
`GET /v1/crew/info` and `GET /v1/crew/capabilities` pass `app_route` the same way;
their handlers ask for the machine owner only when the request carries no verified
app credential. Any other
caller, an installed app's token included, gets
`403 owner_only`, including a valid app credential whose API allowlist excludes
the path. Owner-tier paths under `/v1/crew/owner/` get the same refusal. These
permission errors have the Crew API error shape and no `WWW-Authenticate` header;
an invalid credential still gets `401 invalid_token` with the Bearer challenge.
`GET /v1/crew/bots` passes `app_route` too, and is in `OWNER_ONLY_PUBLIC_ROUTES` under
`crew_api.bots.list`; its handler asks for the machine owner only when the request
carries no verified app credential. The two routes under `/v1/crew/bots/{bot_id}`
do the same, under `crew_api.bots.goals.read` and `crew_api.bots.reports.resolve`.
`POST /v1/crew/chats` and a chat's `/items`, `/stream`, `/messages`, `/cancel`, `/close`,
`/queue`, `DELETE .../queue/{message_id}` and `POST .../queue/{message_id}/run` are in
`APP_SERVED_ROUTES` and pass `app_route`; their scope-table rows name `chats:write`
(`GET /v1/crew/chats` names it beside `chats:list`). An app credential that holds it
reaches only the chats its own grant made (`crew_api_app_chats`): a slot whose owner is
the grant's claim and whose key starts with `grant_chat_`, which no App Kit key and no
`POST /v1/responses` key can. Every other chat id is `404 not_found` for it. Its handlers
skip the machine-owner check for that credential only. Only an installed App's grant can
hold `chats:write`: it is in the installed scopes and not in `local_authorization.SCOPES`,
and `/oauth/authorize` refuses it. The install dialog shows it unticked, and an install
approves it only when the owner ticked it there (`crew_api_grant.TICKED_ONLY_SCOPES`).
The box is marked optional and every other listed scope required. An App that declares it
without `bots:chat` is neither offered nor approved it (`crew_api_grant.NEEDS_SCOPE`): its
chats open with a Bot that scope lets it run. The card's `grantsConsent` names each
such scope it showed a box for under `crewApiBoxes`, ticked or not: an install approves
one only where `crewApiBoxes` and `crewApi` both name it
(`crew_api_grant.install_card_consent`), so a card from before the box, which lists every
declared scope in `crewApi`, approves none. A registry install, or a fresh registration of
a self-managed registry App, whose card showed the box and left it unticked records that
choice (`crew_api_grant.install_card_declined`,
`member-records/app-grants/<app>.declined.json`, `protected_app_declines.write_declined`,
synced to disk before the install record, kept and put back by a failed uninstall):
the app row then lists it under `crewApiGrant.declined`, not `staged`, so no "asks for
new permissions" banner shows, and the app's page has a "Not given" card whose button
approves it through the enable route while the App is on, the call the page's banner
for waiting permissions makes (an `approval_held` answer shows above the page's cards,
as the banner's does); that approval drops it from the record, which a failed approval
puts back. The page's Permissions card
lists the scopes it was given, in the same sentences. An update keeps a ticked scope,
keeps an unticked one not given, and stages a scope the new version newly asks for; a
declined scope is no widening, so it never holds back an automatic update
(`crew_api_grant.still_declined`). Uninstall forgets the record. An install with no box
shown (CLI, a local path, registration) leaves it staged on the app's page. The enable
or update dialog of an installed App, from any page, marks it not given, on its
row, when the App row's approvals say so; while they cannot be read
(`unknown`) it lists nothing as not given. The install dialog's box cannot change while
its confirm is on its way. The terminal install, through the gateway or from files,
lists it apart as not given (`permissions.not_given_lines`). Without it every app
credential gets `403 owner_only` on these routes, the answer the spec gives
(`crew_api_scopes.refusal_for`). The owner's slot list names the
App on each such chat (`app_label`, `crew_api_app_chat_labels`): the grant's
`client_name`, read off the loop and read again once a minute old, so a rename or a
revocation shows on the next list after that, and none for a grant that no longer works.
For such an app: a create takes `{"bot", "title"}` and nothing else, the Bot one the grant
may run now (else `404 model_not_found`), files the chat in one folder the grant owns, and
is `422` while Shared Crew is on. The chat's turns, the ones the owner types there
included, do not read the Bot's guide files and do not work in the Bot's folder: the chat
names no project, so each engine session starts in its own empty folder. Their memory and
lessons are the Bot's own store's, at the grant's memory setting. A message is text only and waits its turn
(`when_busy: "queue"`, the default for it); `files` or `steer` is `400`. The message and
its queue entry carry the grant (`crewApiGrant`), which `crew_api_chat_send.sent_meta`
sets from the found chat and drops from every other send. An edit by the owner or a
teammate that changes the text of the app's queued message drops the grant and the message
id the app was given (`SlotQueueRepository.queue_edit_by_id`): the message is the editor's,
its turn is not the app's, and the app's queue ops on it answer `404 message_not_waiting`.
A turn has one starter: the
queue drain never merges an entry of the app's with one of the owner's
(`crew_api_app_chats.same_starter`), and a turn of the app's entries alone runs under
`dashboard.max_background_turns` (`capped_turn`). Who started a turn is read from one
place: the running turn's record (`crew_api_chat_stream._Turn.starter`, read through
`crew_api_app_chats.running_starter`), and on disk the turn's opening row. Items give only
the turns whose opener is a user row marked with the grant, each up to its first steer or
user row that is not the app's (`app_rows`); a turn a nudge, a subagent or an inject
opened is never the app's. A newest-first page is first read from the newest rows, as
the owner's is (`crew_api_chat_items._window_items`). An oldest-first page, and every
page those rows cannot settle, is the whole read. It itemizes only the app's turns, and
for a newest-first page first the newest of them (`crew_api_chat_items._app_items`). The app reads its chat whatever the grant's memory
setting: its items read passes `withhold=False` to the derivation seam, which then refuses
an unreadable line only. Such a chat is in `open_slots.json` in every memory mode
(`dashboard_persistence.persistent_tabs`), so a restart brings it back to the sidebar in
its mode. The memory setting still decides what the Bot's memory, history search and
consolidation take from it. The stream and the cancel reach only a turn the app
started (else `404 turn_not_running` and `410 response_ended`, nothing stopped). From the
owner's steer the turn is the owner's: `chat_delivery.steer_into_running_turn`, the one
place every steer row is written, marks it before it sends the steer
(`crew_api_chat_stream.steer_sending`). While the steer is sent no call of the turn is
approved for the app. A steer that was taken, or may have been (a write that stalled,
raised after the text left, or was cancelled), clears the starter and records `joined_at`;
in an app's turn it first ends the reply's open segment. Every row the turn writes from then
on carries `afterSteer`, where the app's items end. A call of the app's part whose output
lands from then on or while a steer is sent, or that was open or opened while a steer was
sent, carries `outputAfterSteer`, written in the same update as the output
(`chat_turn.tool_results`, `crew_api_app_chats.past_app_part`): the app's items keep the
call and leave out that output, and the app's stream gives the call's end without it.
An answer the owner gives to a question of the turn while a steer is sent or after it is
not the app's, even when that steer is then refused. When an app's turn passes its stream
record's bound before any steer, the app's stream ends `incomplete` and its items end at the
same point, with the part that passed the bound and no mark of their own. The reply up to
there is cut into a row of its own, and every row after it carries `afterSteer`, so the app
gets nothing more of that turn whether a steer comes or not. A steer that joined first keeps
its own cut. One refused, kept to queue, put in the queue by the
turn's own end, drained as a turn of its own, or discarded gives the turn back to the app,
though a call already left to the owner meanwhile stays the owner's. Which it was is decided
only once the queue has been checked. `test_crew_api_app_chat_steer_states.py` holds one test
per outcome.
`test_every_steer_written_to_a_turn_passes_the_one_mark` lists every steer writer, in
either spelling, with why it may skip the mark: the app's stream gives the parts from before it, then
`response.incomplete`, and a stream opened later is `404 turn_not_running`. The queue
lists, takes back and runs only the app's own entries, and a run is `409 chat_busy` while
a turn the app did not start runs. A close is `409 chat_busy` while any turn runs or a
message of the owner's waits; once the owner closed the chat a send is `409 chat_closed`.
`PATCH` and `/reopen` stay the owner's. Every turn in such a chat runs as the grant's,
under `dashboard.max_background_turns` even after the owner typed in it; the grant's
listed-call approvals answer only a turn the app started and the owner has not steered
into (`crew_api_unattended.approve_listed_call`, `running_starter`); one still waiting on the
transport when the owner steers is withdrawn and left to the owner. A revoke and an
uninstall end the grant's work the same way (`crew_api_response_cancel.end_grant_turns`):
the app's queued messages are taken back and the owner's held
(`crew_api_app_chats.settle_revoked`), then the running turn stops whoever started it. A
revoke settles its chats as soon as it is asked too, so no queued message of the app's
starts in between; a pause stops the turns alone. The owner's next message there is refused with
the row `crew_api_app_chats.refusal` gives from the grant record read at that turn's
admission: `REVOKED_TURN_REFUSAL` once the grant ended, `PAUSED_TURN_REFUSAL` while it is
paused, `OFF_TURN_REFUSAL` while the installed App is off. The owner's copy of such a chat
carries no grant and leaves the app's folder for where a new chat of theirs goes
(`copy_folder`).
`GET /v1/crew/chats/{chat_id}/stream` (`crew_api_chat_stream_route`) asks for the machine
owner for any other caller, so a Shared Crew teammate gets `403 owner_only`.
Past the owner gate, `GET /v1/crew/chats` and a chat's `/items` ask
`crew_api_teammate.chat_reader_refusal`, which admits a Shared Crew teammate
(`teammate_access.teammate_passes_owner_gate`) and otherwise asks for the machine owner
(`_host_owner_refusal`). They are the only chat routes that serve a teammate
(`crew_api_teammate.ROUTES`); a chat's `/stream` and `POST /v1/crew/chats` answer
them `403 owner_only` ([shared-crew.md](shared-crew.md), "What a teammate may do").
`POST /v1/crew/chats` (`crew_api_chat_create`) shares its path's row in
`OWNER_ONLY_PUBLIC_ROUTES` with the `GET`. For any caller but an app with `chats:write`
its handler asks for the machine owner. While
Shared Crew is on it makes nothing (`422 capability_unavailable`). It then asks
`crew_api_chat_rows.listed` whether the chat list would give the owner a chat this request
makes, and answers `403 owner_only` when it would not: the sender is a person the gateway
does not recognize as the owner. It then calls the dashboard's own `POST /api/chat/slots` handler on a clone of the request that keeps the
caller's identity and `request.remote`, so a caller the Kiro relay named is still a
remote one there. The owner's remote credential is not on its list for this route either:
`403 owner_only` on the entry port, whatever its scopes.
`PATCH /v1/crew/chats/{chat_id}` (`crew_api_chat_edit`) is in `OWNER_ONLY_PUBLIC_ROUTES`
under `crew_api.chats.update`, with the same two checks and no scope in its row.
`POST /v1/crew/chats/{chat_id}/close` and `/reopen` (`crew_api_chat_close`) are in
`OWNER_ONLY_PUBLIC_ROUTES` too, under `crew_api.chats.close` and `crew_api.chats.reopen`;
only the close passes `app_route`, and for any other caller both ask for the machine owner.

`POST /v1/crew/chats/{chat_id}/messages` (`crew_api_chat_send`) has the same two checks
under `crew_api.chats.messages.create`. It then calls the dashboard's own `POST /api/chat`
handler on a clone of the request that keeps the caller's identity and `request.remote`,
so a caller the Kiro relay named is still a remote one there.
`GET /v1/crew/chats/{chat_id}/queue`, `DELETE .../queue/{message_id}` and
`POST .../queue/{message_id}/run` (`crew_api_chat_queue`) have the same two checks under
`crew_api.chats.queue.list`, `.delete` and `.run`; the last two call the dashboard's own
queue handlers on such a clone.
`POST /v1/crew/chats/{chat_id}/cancel` (`crew_api_chat_cancel`) has the same two checks
under `crew_api.chats.turn.cancel`.

The four `/v1/crew/inbound-webhooks` operations (`crew_api_inbound_webhooks`) have the same two
checks under `crew_api.inbound_webhooks.list`, `.create`, `.delete` and `.rotate`, with no scope in
their rows: a webhook token starts turns under the chat's own approval mode, so only the person
whose chat it is makes or replaces one. The token and the signing secret leave in the create's and
the rotate's answer alone, with `Cache-Control: no-store`, and are never in the idempotency store.
Three app routes are not behind `owner_route`: `POST /v1/crew/bots`,
`POST /v1/crew/github/commands/{command_id}` and `GET /v1/crew/grant`. Their handlers judge
their callers themselves, and each is registered through `crew_api_owner.app_route`, which
serves an app's request to it as `owner_route` does: the credential is judged again once the
body is read, and again before the answer leaves (`judged_answer`: every answer of the read,
a 4xx of a change). A request writes at most one `denied` row, and only the shell lets it
out: a `denied` row the handler or the SDK it calls writes (`crew_api_owner.denied_row`, the
`on_denied` hook of `GithubCliSDK` and `AppMembersSDK`) is held, and written as the request
ends on every exit, an unexpected error's too; a refusal of a judgement, the last check's
included, drops the held rows and carries its own one row. An unexpected `HTTPException`
is answered as a contract error. A row of what really happened (a command that ran, a Bot
made) is never held. An answer `judged_answer` already judged, or a refusal a judgement
gave, is not judged again. `crew_api_auth.refused_again` judges the credential first, by
the judgement the shell left on the request or else by the row of the route it matched. Every app-served `/v1` route in
`crew_api_scopes.ROUTES` is served through one of the two shells
(`test_crew_api_app_route_shell.py`). The grant read's handler
calls `crew_api_scopes.require_scope` with its own key, answers a first-party session
`404 not_found`, finds the grant's work folders, judges an app's credential again, and
then reads the grant named by that credential. Status, scopes, entitlements, Bots, limit
and which folders are given come from this last read; an installed App's work folder, which
goes only with its grant, comes from the earlier one.

#### SSM listener: a Crew invite instead of a token

A request whose LOCAL socket is the loopback SSM port (`ssm_gate.SsmGate.owns`;
the listener exists only while `dashboard.shared_crew.ssm` is on, default off) is
decided by `token_auth_middleware(ssm_gate=...)` before any other step, and never
enters the token flow. The only credential is a Crew invite
(`shared_crew.ssm_invites`), presented once as `?ssm_invite=<id>.<secret>` and kept
in an `HttpOnly`, `SameSite=Lax` cookie. A dashboard token, an app token and
`X-Internal-Secret` are ignored or refused, strict internal paths are refused, and
the request is the dashboard user `ssm:<invite id>` with `auth_ssm` set, so
`is_owner_dashboard_request` is false and `origin.is_direct_local_request` is false
for it. It cannot mint a bearer link (`_caller_bounds` lends it no lifetime). A
revoked invite fails the next request, and an open response is closed within 15 s.

#### Entry port: the Crew API for a reverse proxy, and nothing else

`dashboard.entry_port` (default `0`, off) names a second port on both loopback
addresses (`127.0.0.1` and `::1`) for a reverse proxy the deployer runs on this
machine to forward callers on other machines. The addresses are fixed in
`entry_gate.BIND_ADDRESS` and `entry_gate.IPV6_BIND_ADDRESS`, and the bind address
is not configurable. `PATCH /api/config/kirocrew` does not change
`dashboard.entry_port`: it has no rule there, and `config_all_settings.READONLY_REASONS`
lists it read-only with reason `reach`. The route answers the machine owner `400`
`field not editable`, and a person the owner let in `403` `owner_only`. It is set in
the config file or with `kirocrew config set` on the machine.
`entry_gate.start` binds the port right after the gateway's
own port starts serving and before the gateway's other loopback address is bound,
through the gateway's own `_bind_once`. The port opens in the regular and the
headless `kirocrew gateway` only; the API-only server (`--slack-only`) never
opens it and logs a warning when it is set.
Both addresses are taken, so a proxy that dials `localhost` reaches only the
gateway. A machine with no IPv6 loopback (binding `::1` fails with
`EADDRNOTAVAIL`, `EAFNOSUPPORT` or `EPROTONOSUPPORT`, or `::1` does not resolve)
serves `127.0.0.1` alone and starts. `dashboard.entry_port` is one value per data
home, so a second gateway started on the same data home (another `--port`) finds
the entry port held by the first and does not start (`EntryPortError`).

On Windows one failed accept closes a listening socket for good, so each entry
listener has a listener guard there (`_arm_entry_listener_guards` in
`server_runtime/listener_claims.py`; none is armed on Linux and macOS). A guard
rebinds the loopback address and port it read from the live socket, through
`_bind_once`. Its probe sends no request, so it writes no row to the security event
log: it checks that the listening socket is open and hears a failed accept from the
event loop.

When a guard cannot rebind, the gateway closes the entry port and keeps running
(`_close_entry_port`): it stops the entry guards, closes both entry listeners, and
keeps serving its own listener, whose guard is unchanged. The owner is told in three
places: a WARNING log line, a critical dashboard notification that carries a key, so
the bell holds one, and `GET /api/status`, whose
`entry_port_closed` field holds the reason (empty while the port is open) and which
`kirocrew status` prints as `Entry port: closed`. `GET /v1/crew/info` does not carry
it. The next start removes that notification once it is past the entry port's
start, whether the port opened or is set to `0` (`entry_gate.clear_closed_note`);
no other notification is touched. The gate stays set after the close: a request
on an entry connection that is still open is still an entry request and is answered 503 `instance_unavailable`
with `Connection: close`, and the gateway then closes that connection; it is never
served as a request from this machine. Nothing reopens the port; a restart of the
gateway does. The entry guards are stopped with `ListenerGuard.retire`, which does
not cancel a rebind a guard had already begun: that rebind finishes after the
close, and `_reclose_entry_listeners` closes its listener again (pinned by
`test_a_rebind_that_lands_after_the_close_is_closed_again`). A request that
reaches that listener before it is closed is answered 503 as well (pinned by
`test_a_listener_reopened_after_the_close_still_refuses_as_the_entry_port`).

The entry guards
are armed right after the guard of the gateway's own listener, and the guards are
stopped in the reverse of the order they were armed. The entry binds are awaits
between a listener's start and its guard, so the start then asks whether the
gateway's own listener or an entry listener is already closed
(`_listener_closed_before_arming`). If one is, the start stops the guards, publishes
nothing and releases what it holds. It then exits with status 69 for the gateway's
own listener, and raises `EntryPortError` for an entry listener, as it does when the
entry port cannot be bound. The port the gateway publishes and reports
under `--port auto` is the port of the socket it reserved (`served_port`), not the
first address of the runner, so another listener on the runner does not change it. A restart
on Windows right after the entry port served requests may fail to bind it (#42255).

The values below stop the regular and the headless
`kirocrew gateway` only: the API-only server (`--slack-only`) does not check the
value, logs its warning and starts.

These also stop the gateway's start with `EntryPortError`, and leave no entry
listener and no gate behind:

- an integer that is neither `0` nor 1024 to 65535;
- the gateway's own port;
- `dashboard.shared_crew.ssm_port`, while the SSM listener is configured to run
  (Shared Crew preview on and `dashboard.shared_crew.ssm` true). With the SSM
  listener off, an equal number is accepted;
- a port that cannot be bound on `127.0.0.1`, or on `::1` for any reason other
  than a missing IPv6 loopback. `EADDRINUSE` on `::1`, another process holding
  `[::1]:<port>`, is one of these.

`start_dashboard` checks the value (`entry_gate.configured_port`, the Windows rule
and the first three items) as soon as the config, the gateway's own port and the
SSM decision are known: before any app backend is spawned and before the gateway's
own port serves. A port that cannot be bound is found only by the bind in
`entry_gate.start`, after the gateway's own port serves; the start then closes
what it opened.

The shared config validation replaces a wrong-typed value (for example `8443.5`,
`"abc"`, `true`, or `null`) with the default `0`, so the entry port stays off. It
logs `Config: type mismatch at 'dashboard.entry_port': ...; using default`.
Legacy numeric handling coerces a numeric string such as `"8443"` or an integral
float such as `8443.0` to the integer `8443`, so the port opens if it can be bound.
The startup output of `kirocrew gateway --headless` shows whether the entry port is
off or gives its `127.0.0.1:<port>` address, the one a proxy on this machine dials;
the output of `kirocrew restart` has no entry-port line. The port it prints is the
one the gateway bound (`entry_gate.bound_port`, read from the gate `entry_gate.start`
set), not the configured value. When the port is on, the next line says that the
proxy must send a `Host` that names `127.0.0.1`, `[::1]` or `localhost`
(`entry_gate.HOST_HINT`), and the log line `entry_gate.start` writes when the port
opens says the same. Pinned by
`test_the_printed_credential_command_names_the_bound_port`,
`test_bound_port_reads_the_gate_the_start_set` and
`test_a_headless_start_prints_the_bound_entry_port`.

A request arrived on the entry port when its LOCAL socket is that port
(`entry_gate.EntryGate.owns`), never because of a header. `entry_gate_middleware`
sits just inside the relay-header strip in the dashboard chain, outer to the deny-audit
boundary and the web origin routers. While an entry gate is set, a request whose
connection is already gone (`request.transport` is `None`) is answered
`400 invalid_request` on any port, because its socket cannot show that it did not
arrive on the entry port; pinned by
`test_a_request_whose_connection_is_gone_is_refused_while_an_entry_gate_is_set`.
So is a request whose local socket address cannot be read (`EntryGate.can_read_socket`:
reading it raises, or it is neither a `(host, port, ...)` tuple nor the unix socket
site's path string); pinned by
`test_an_unreadable_socket_address_is_refused_while_an_entry_gate_is_set`.
For a request on the entry port it:

1. sets `auth_entry` (`origin.ENTRY_REQUEST_KEY`), so `origin.is_direct_local_request`
   is false and `origin.is_proxied_request` is true for it whatever forwarding
   headers the proxy sent or left out. An app credential from local authorization is
   therefore refused there, as through any forwarder;
2. answers `400 local_credential_refused` when the request carries a header that
   authenticates a process on this machine (`kiro_relay.limits.LOCAL_CREDENTIAL_HEADERS`:
   `X-Internal-Secret`, `X-Local-Secret`, `X-App-Secret`), whatever the path;
3. answers `404 not_found` for any path that is not a Crew API path
   (`is_crew_api_path`), the frozen `/v1/chat/completions` included. An
   unregistered path under `/v1/`, an unregistered Owner path included, is
   `404 not_found` from the gate (no route matches the path, so
   `request.match_info.http_exception` is an `HTTPNotFound`), such as
   `/v1/chat/completions/x`. Token auth matches its internal paths by prefix, so a
   child of the frozen path would otherwise take a branch that reads the cookie or
   `?token=` and not the bearer. Pinned by
   `test_a_path_no_route_serves_is_404_from_the_gate_on_the_entry_port` and
   `test_an_unregistered_owner_path_is_404_on_the_entry_port`. A wrong method on a
   registered Crew API route passes this check and, once the gate's `Host` check
   (`400`) and bearer check (`401`) below pass too, is answered `405`, as on the
   gateway's own port; token auth chooses its branch by path, and no registered route sits at or
   under an internal `/v1` path other than the frozen one. Pinned by
   `test_a_wrong_method_on_a_crew_api_route_is_405_on_both_ports` and
   `test_no_registered_route_sits_under_an_internal_v1_path`. On either port that `405`
   is the Crew API's own error body, `invalid_request_error` / `method_not_supported`,
   with `X-Request-Id`, `Crew-API-Version` and the router's `Allow` value
   (`crew_api_errors.method_not_supported`). (The same layer answers a name in an
   `/api/` address that cannot be one, a NUL byte, a separator or `..`, with `400
   invalid_name`: the code that builds the path refuses it with
   `invalid_name.InvalidNameError`.) `spa_fallback` makes it from the router's
   `405`. The router raises that `405` only after every middleware has passed the
   request on, so every check that refuses a caller has run first:
   a caller with no credential is still `401`, an app credential is still refused as it
   was (`403 owner_only` on the gateway's own port, `401` on the entry port), and
   since no handler runs, `DELETE /v1/responses/{response_id}` answers the same whether
   the id names a response. A route outside the contract (`/v1/chat/completions`, every
   `/api/` route) keeps the router's `405`. Pinned by
   `test_a_method_a_crew_api_route_does_not_serve_is_the_contracts_405`,
   `test_a_caller_without_a_credential_is_refused_before_the_405`,
   `test_an_app_credential_is_refused_before_the_405`,
   `test_deleting_a_response_answers_the_same_whether_the_id_names_one` and
   `test_a_route_outside_the_crew_api_contract_keeps_the_routers_405`;
4. answers `400 invalid_request` unless `Host` names `127.0.0.1`, `[::1]` or `localhost`, so
   no web origin the gateway routes by host name, an app's backend included, is
   served on this port;
5. answers `403 owner_only` when the path or the matched route is an Owner route,
   a wrong method on a registered Owner path included
   (`test_a_wrong_method_on_an_owner_route_is_403_on_the_entry_port`). One exception
   goes on to token auth: a route in `crew_api_owner_remote.LISTED` whose bearer is an
   access token that local authorization signed for an `owner_remote` grant
   (`entry_gate._for_remote_owner`). Token auth answers it, 401 once it is expired or
   revoked. An app's token is still 403 `owner_only` here;
6. answers `401 invalid_token` when the request sends no `Authorization: Bearer`,
   so a cookie is never a credential there, and a `?token=` without a bearer is
   refused by this check of the gate, before the token flow. The one route it lets
   through without a bearer is `POST /v1/crew/token` (`crew_api_auth.SECRET_EXCHANGE_ROUTES`),
   where an app trades an entry grant's secret for its first token. Pinned by
   `test_a_cookie_is_no_credential_on_the_entry_port` and
   `test_a_query_token_is_no_credential_on_the_entry_port`.

A request that passes goes on to the token flow above and its bearer is verified by
the same code as on the gateway's own port, with the request read as forwarded. So
an app credential that `GET /v1/models` serves to a caller on this machine is
answered there as a credential that does not verify (`401`), and an Owner route
answers it `403 owner_only`. Pinned by `test_entry_gate.py`
(`test_an_app_credential_served_on_the_gateway_port_is_401_and_owner_403_on_the_entry_port`).
Arriving on the entry port grants nothing.

The CSRF origin check (`csrf_middleware`, `origin.check_origin`) sits between the
entry gate and token auth and decides a request on the entry port by the same rules
as on the gateway's own port; the entry gate's mark does not change it.
A request it refuses receives a plain-text `403`, not the Crew API error shape.
A request with no `Origin` and no `Referer` from the proxy's loopback address is not
refused by this check, which lets a plain API client POST through the entry port.

A request on the entry port is never given a tailnet identity, whatever headers it
carries: `tailnet._forwarded_peer_candidate` answers `None` and
`tailnet.is_forwarded_tailnet_request` answers false for it, so the daemon is not
asked, the audit names the token's subject, the tailnet allowlist neither admits nor
refuses it, and a bearer's first use pins it to the key `ip:127.0.0.1`, whichever
loopback address the proxy connected from, because every connection on the entry
port is that same-machine proxy. So a proxy that dials `localhost` and reaches the
port over both `127.0.0.1` and `::1` is served with the same bearer. Off the entry
port a DIRECT request (`token_auth_tokens.address_pin_key`: no forwarding header, not
SSM, no verified tailnet peer) from `127.0.0.1`, `::1` or `::ffff:127.0.0.1` gets the
same key, because the gateway listens on both loopback addresses and `localhost`
resolves to both, so one local window reaches it from either. Every other request
keeps `ip:<request.remote>` exactly as the socket reports it: a forwarded request,
any other address (including another `127.x` address), a scoped or unreadable
address, and `ip:unknown` when there is none. The pins are in memory, so one stored
under the old key does not outlive the restart that brings this change. The
boot-bound rotation in `auth_refresh._rebind_rotated_token_to_peer` pins through
the same function. Successful use of an existing address pin
on the entry port marks it shared for Security Posture without changing its key or
expiry, and later direct use does not clear that mark, as pinned by
`test_an_entry_request_marks_an_existing_address_pin_shared_without_rebinding`. Pinned by
`test_entry_gate.py`
(`test_a_bearer_pinned_through_the_entry_port_is_served_over_either_loopback_address`,
`test_a_bearer_pinned_on_the_gateway_port_is_served_from_the_other_loopback_address`,
`test_token_auth_loopback_pin.py`,
`test_an_entry_request_has_no_forwarded_tailnet_candidate`,
`test_an_entry_request_is_never_a_forwarded_tailnet_request`,
`test_an_allowlisted_forwarded_address_names_nobody_on_the_entry_port` and its
siblings, which send the same requests to the gateway's own port).

For the person who sets the proxy up: the address pin does not tell callers behind the
proxy apart. Every session bearer used through the entry port is pinned to `ip:127.0.0.1`
(`token_auth._peer_key_for_request`), an installed app's token is not address-pinned at all,
and a session bearer first used on the gateway's own port from `127.0.0.1` is served through
the entry port too. So a bearer that leaks works for any caller the proxy forwards, for as
long as the bearer is valid; `kirocrew logout` ends every session bearer.

**Entry grants.** An app on another machine gets its Crew API credential from the
owner, not from local authorization. The host owner makes the grant on this machine
with `POST /v1/crew/owner/grants` (`crew_api_entry_grants.create_entry_grant`; the
writer is `local_authorization_entry.create`; a field outside
`crew_api_entry_grants.CREATE_FIELDS` is `400 invalid_request`, "unknown field: <name>",
and makes nothing): scopes that need no entitlement except
`bots:chat` and `bots:wake`, Bots, and `expires_in_days` (90 when left out, at most
365; a proposal). An entry grant cannot hold the scopes in
`local_authorization_entry.NOT_OFFERED`, and a body that asks for one is 400 and makes
nothing. It cannot hold `bots:chat` because it can be handed to another company's app,
and the rule that a credential issued to a third party's product holds a Bot only while
every tool that Bot runs without asking is read-only is not built. It cannot hold
`bots:wake` because the wake route wakes Bots only for a local grant
(`crew_api_bot_wake.bots_a_wake_may_run`). The answer carries the grant, a
`client_id` (`ent_`) and a `client_secret` (`ecs_` and 32 random bytes); the record
keeps the secret's SHA-256 digest only. A fast hash is sound for a secret of 32 random
bytes. The app trades the pair at `POST /v1/crew/token`
(`crew_api_entry_grants.api_token`) for a 5-minute access token of the grant, with no
refresh token:

1. Token auth lets the route through without a credential only when the request
   arrived on the entry port and sends no `Authorization` header
   (`token_auth_paths._exact_method_bypass`). On the gateway's own port it is a Crew
   API route like any other, and past token auth the handler answers anything but the
   entry port, or a request the relay delivered, `404 not_found`.
2. The body is an urlencoded form of at most 1 KiB, each field once, with
   `grant_type=client_credentials`; anything else is `400 invalid_request`. Other
   fields are ignored, as RFC 6749 section 3.2 asks of a token endpoint, so an OAuth
   client library that adds one (`scope`, say) is served.
3. An unknown `client_id`, a wrong secret and a paused, revoked or expired grant all
   get the same `401 invalid_client`; only the `crew_api.token` audit row says which
   (`unknown_or_revoked`, `bad_secret`, `malformed`, `paused`, `expired`). The secret
   is compared in constant time, and an unknown client id is compared against a fixed
   digest, so each failure does the same work. Nothing about the grant is read out
   before the secret matches.
4. Failures are counted by the shared creation limiter (`create_rate_limit`), in the
   budgets `ENTRY_TOKEN_CLIENT_FAILURE` (10 per client id) and
   `ENTRY_TOKEN_PEER_FAILURE` (100 per connection peer, the socket's address, never a
   header), each over its `WINDOW_SECS` (300 s); both numbers are proposals. Once
   either budget is spent, a failure is answered `429 rate_limited` with `Retry-After`
   set to the whole window. The route reads the budgets only after the secret failed,
   and spends them only when both have room. A correct
   secret is still served: it is 32 random bytes the gateway made (256 bits, never
   chosen by a person), so guessing is not a threat a lockout must slow, and a client
   id is not secret, so a lockout would let anyone who knows one keep that app out.
   The limit answers a failing caller 429 and stops counting a key at its limit;
   it does not make a failure cheaper. A wrong
   or rate-limited attempt still costs one digest, one read of the grant record and
   one audit row. An unknown client id
   is counted like a known one. A client id without the shape this gateway makes
   (`local_authorization_entry.CLIENT_ID_RE`) is counted and audited as the one
   placeholder `client:malformed`, never as its text, which may be the secret sent in
   the wrong field; a real app always sends a well-formed id, so that shared budget
   cannot keep one out.
   The counts live in the process; the limiter's sweep drops a key once its every
   failure has left the window. Every connection on the entry port comes from the
   proxy on this machine, so the peers are its few loopback addresses, and each one
   records at most 100 failures, so at most 100 client ids, per window.
5. The token answer has no `crew_endpoint`: the entry port's loopback origin is no
   address for an app on another machine, which already knows the entry's.

The secret is in the creation answer alone: never in a log line, an audit row, an event
or a later answer. The grant is listed, paused, resumed and revoked through the Owner
grant routes like any other, and the next request of its token is refused. Pinned by
`test_crew_api_entry_grants.py`.

**Remote owner credential.** The owner's own program on another machine gets a grant of
kind `owner_remote` (`crew_api_owner_remote.py`). It is stored, traded, limited, listed,
paused and revoked as an entry grant is. What differs:

1. **Made on this machine only.** `POST /v1/crew/owner/grants` with `kind: owner_remote`
   is `403 owner_only` unless the request came straight from this machine: over loopback
   (`is_direct_local_request`) or over the gateway's own unix socket from the same OS
   user (`_unix_peer_is_self`), with no forwarding header and no relay, and from the owner's own
   process (`member_memory_auth.called_by_the_owners_own_process`): one
   `/api/token/local` gives the owner's session to, so not a container that shares the
   loopback or an agent's sandbox, and no App's backend, whether this gateway started it,
   adopted it or finds it in the pidfile of an earlier one. It is refused too while it
   cannot be told: the pidfile, a backend's Windows Job or the caller's chain of parents
   cannot be read, or a backend is being stopped. What a stopped backend that this gateway started
   left running in its process group or Job stays that App's. This is no fence against App code that runs unconfined as
   the owner's OS user: a backend's process that left its session, what a stopped
   backend that this gateway adopted left running, what an exited Windows
   backend with no Job left behind, and an App's lifecycle script or hook are not found, and
   they can read the owner's local secret anyway. The host owner's
   session from another machine is refused too. `kirocrew grants create-remote` is the
   terminal's way ([cli](cli.md)).
2. **Terms.** Scopes from `crew_api_owner_remote.SCOPES`; any other is 400, and so is one of
   `NEEDS_MANAGE` (`bots:restart`) without `bots:manage`. 30 days when
   left out, at most 90. `bots` and `chat_titles` are 400, an empty one too. The Owner
   `PATCH` of such a grant refuses `bots`, `entitlements` and `workspace_roots` with 422
   `capability_unavailable`, an empty list too: it keeps no such list, so nothing would be
   narrowed. Its `bots` read `{"mode": "all"}` wherever the owner sees the grant, and
   `kirocrew grants` prints `all`: its scopes alone bound it.
3. **Its routes are a list.** `crew_api_owner_remote.ROUTES` maps each scope to
   `(method, path pattern)` pairs, written out by hand and never read from
   `crew_api_scopes.ROUTES`. Any other route is `403 owner_only`; a listed route whose
   scope it lacks is `403 insufficient_scope`. A new route is refused until a person
   lists it (`test_only_a_listed_route_lets_the_credential_in` walks the route table).
   What it may do is what its scopes say when it is made. No route tells it:
   `GET /v1/crew/capabilities` is 403 `owner_only`, and it reads the version from
   `GET /v1/crew/info`. Its limits are `REQUESTS_PER_MINUTE` (600 requests in any 60 seconds,
   or the lower number the owner set) and `_MAX_PROMPT_BYTES` (102,400 bytes for the prompt of
   one turn, `instructions` and the conversation's earlier turns counted).
4. **It is not the owner.** Token auth publishes `owner-remote:<grant id>` as both
   `request["user"]` and `request["app"]`, and the credential under `REMOTE_KEY`, never
   under `CREDENTIAL_KEY`. So every owner check refuses it unless the check asks
   `crew_api_owner_remote.admitted`: `require_owner_dashboard_request`,
   `_host_owner_refusal`, `_deny_app_caller` and the two Bot reads do. The health and restart
   routes then ask `crew_api_owner_bot_config.remote_refusal`: a Bot the credential did not make
   is `403 insufficient_scope`, and a restart asks again right before its Stop.
5. **Turns.** A turn runs in an owner session and follows
   [the Trust and YOLO table](../../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)
   as every session of the owner's does. It opens in the Bot's approval mode, `trust` when the
   Bot has none set, and a Trust or YOLO the owner turns on reaches it, also while it runs. So
   under YOLO whoever holds the credential can have nearly every tool used without asking. With
   neither on, a call that reaches Kiro Crew's approval step waits for an answer. The class held
   for a person shows its card on every call, and that card, like every deny rule's, is allowed
   on the dashboard only (`403 approval_requires_dashboard`). The credential turns no mode on,
   sets no Bot to one but `normal`, and saves no answer for later calls. Hard refusals, the
   sandbox and the audit are the owner's own turns'. Its session key is `resp-r-` and 32 hex
   characters (`remote_turn.is_turn` matches the whole name). A turn of an App, a teammate or an untrusted channel sender
   takes no mode. Two more things do not ask: a tool the agent's configuration
   approves in advance (the engine runs it, and the call never reaches the approval step) and a
   tool a hook approves. An approval nobody
   answers is declined after `agent.tool_approval_timeout_secs` (600 by default, less when
   the turn has less time left), reads `expired`, and the turn goes on without the tool.
   With too little time left to wait, the tool is declined at once and leaves no approval
   record. Crew's own tools leave no work of the turn behind: it starts no Crew sub-agent,
   workflow, task run, job, loop, monitor, resource wake or hook, and creates and controls no other session
   (`remote_credential_caller`), since each would outlive a revoke.
   `remote_turn.LEAVES_WORK` is the one table of those tools (every verb a
   channel agent may not call, `CHANNEL_AGENT_BLOCKED_DISPATCH_TOOLS`, and some more), and
   `mcp_shared_calls.call_tool_with_logging`, which every built-in tool server calls its
   tools with, refuses them. The gateway asks the same `remote_turn.is_turn` in
   `card_send._delegation_refusal`, the spawn gate, `autonudge_authz.loop_hosting_refusal`
   and `target_authorization`, for a call whose tool server could not tell its session.
   A call that names no session could be such a turn's. So the same wrapper refuses one of
   those tools to it, `register_hook` included, whenever this gateway holds a record of an
   `owner_remote` grant in any status (`remote_turn.unidentified_refusal`). It asks the
   gateway (`GET /api/crew-api/remote-credential-record`, open to the internal secret alone,
   which answers `held` true or false and nothing else), and no answer refuses too. With no
   such record the call is made as before. On a gateway with one, every caller that names no
   session is refused, not the remote credential's alone. A revoked grant's record goes at
   the first write once its last access token has ended, and the refusal with it; an
   expired one's stays until the owner revokes it. The key needs no live session,
   so a late call is refused too. `test_remote_turn.py` fails for a new built-in tool nobody
   has sorted; an app's own tools are not sorted, since only the app knows what they do. A
   shell command that was allowed can do what the owner's shell can. The session is closed
   when the turn ends (`_release_workspace`), which ends its engine process, so the engine's
   own sub-agents and background shells end with it; until then a sub-agent's tool that asks
   does so in this turn. To run unattended, a program needs both `responses:write` and `approvals:answer`. Slash commands
   and mentions are off, and it has no person's authority over session directives. Its entry in `ResponseStore.live` names the grant, so the grant reads and
   cancels only its own turns, a `background: true` one included. A revoke or a pause stops them, and so does the grant's
   end (`crew_api_responses._stop_when_expired`, which reads the end again each minute, since
   a renewal may bring it nearer, and reads a pause as an end). A stop whose write went
   through and whose sync failed answers 503 and stops them too. The grant is asked for once more from
   memory right before the turn starts, and right before an approval is answered.
   A yes it gives to a card whose turn went on without the answer is kept for the same call
   made again. When that call comes, the grant is read once more
   (`crew_api_owner_remote.yes_holds`): revoked, paused, renewed or ended by then, the yes is
   not used and the call draws a new card. So does a call whose yes is past its own deadline;
   a call whose desktop run was stopped is declined. A revoke does not take back a step that
   has already begun. Pinned by `test_owner_remote_late_yes.py`.
   A request refused before its turn starts leaves no conversation: one it
   made is removed (`ConversationStore.discard_unused`), one its caller named stays.
   A request already let in is not judged again, as an App's is: after a revoke, a pause or
   the grant's end, a read, a replay or a retry that is already open may still be answered,
   with what its scopes let it read: the output of its own turns, and with those scopes the
   owner's approvals and Bots. The next request is refused and its turns are stopped.
   Pinned by `test_owner_remote_self_revoke.py`.
6. **Bots.** It sets the fields of `BOT_FIELDS` alone, `approval_mode` only to `normal`;
   any other field, one added later included, is `403 insufficient_scope`. The gateway
   writes `source` as `owner-remote:<grant id>`, and a `PATCH` or `DELETE` of a Bot with
   another source is 403. The write compares the source again under its locks, so a Bot
   given to someone else after that check is `409 changed_since_apply`. The grant is asked
   for once more there, right before the file is changed (`run_twin`): one that was paused,
   revoked, renewed or has ended by then is `401 token_revoked`, and nothing is saved.
7. **Renewed under the same id.** `POST /v1/crew/owner/grants/{grant_id}/renew`
   (`local_authorization_entry.renew`; `kirocrew grants renew-remote`), under the rule of
   1, gives the grant a new secret and a new end. The id, client id, name, scopes and a
   pause stay, so its Bots and turns stay its own. The record counts renewals
   (`RENEWALS`) and the token carries the count, so `verify` refuses every token made
   before the last one, and `stopped_in_memory` refuses a request already let in with
   one. A running turn goes on, to the new end. An expired grant can be renewed: its
   record is kept and listed until the owner revokes it. A revoked one is 404.
8. **Audit.** Making and renewing a grant write `local_auth.entry.create` and
   `local_auth.entry.renew` twice: `requested` before the record is written, then `created` or
   `renewed` only once the record was replaced, as every other change of a grant does
   (`local_authorization_audit.write_audited`). A `requested` row with no second row means the
   change was not made, or that its second row was lost: that one is queued, so a busy log does
   not hold up a revoke. Each request writes the `crew_api.app_credential` row with the caller, the
   method and path, the client id and the grant's name.
9. **The Bots it woke end with it.** `dashboard/remote_woken.py` keeps one record for each
   Bot chat the credential woke (`member-records/remote-woken/`, which no sandboxed session
   can read or write), written by `mark` before the wake runs. No route writes one yet: the
   wake of a remote credential is not built. While it stands, `limited` is true for the Bot's
   chat, each of its workers and each sub-agent of these, and not for a turn the owner typed
   in the Bot's own chat. A limited session is refused, with `remote_credential_caller`, what
   the end would not stop: the delegation routes of `card_send` except session control and
   sub-agents, `session_release` and `session_handoff` (`target_authorization`), and, in the
   tool servers, each tool of `remote_turn.LEAVES_WORK` that `ENDS_WITH_THE_BOT` does not
   name. Once the credential is revoked, paused or over, also while the gateway was down, each
   of those Bots is paused once, as by its profile's Pause. Turns that wait for the person,
   background jobs and every sub-agent are stopped until none is left, and the patrol that the
   gateway itself armed for work given out (`default_patrol`) is removed. Then the
   limit goes, and the record stays (`over`) until the whole pause is lifted: it names what the
   owner typed and still waits, and what was dropped since and no notice says yet. Before that
   a resume is refused (503 `still_stopping`), since
   what still runs would go on. The owner resumes the Bot on its profile or
   with `kirocrew grants resume-bot`; neither a resume nor a renewal of the credential does.
   **Only what the owner typed outlives the end.** `remote_ended.drop_rest` takes every other
   waiting message of the Bot and its workers away, with the unread reports and clicks, and
   the pause record (`owner_only` in `crew_pause.py`) never owes a turn the owner did not
   type, so a resume runs none of it. The owner's messages are known by the mark the gateway
   put on the queue entry (`_directive_owner_origin`), never by their text; the record names
   them (`kept`) before anything is stopped, and after a restart it alone counts. An entry
   nobody can tell counts as not the owner's. A waiting wake of an app or of the owner's own
   program stays: the gateway keeps it under its sender's name and asks again before it runs
   whether that sender may wake the Bot. A wake with a name of neither kind goes. One row in
   the Bot's thread (`meta.dropped`) says how many pieces of work went. It is a `card` row:
   the Bot's own chat draws those and no `notice` row. Counted too: what waits in a webhook's
   inbox, a turn that waits for its usage limit, one that the dispatch gate stops
   (`turn_voided`), and those that a gateway stop cuts meanwhile (`count_cut`). The bell says it
   while the Bot's chat is closed, under a key of its own for each notice
   (`dropped-work:<end>:<count>`), and a piece leaves the record only once the chat's file or the
   bell's holds the notice. The count is what the gateway could read: a turn whose chat
   cannot be read is stopped and not counted. An inbox that is not open holds the end and the
   resume; what an inbox kept is dropped while its setting is off too, and a message whose row
   the chat's file holds ran and is not dropped. After a pause file that could not be
   understood (`crew_pause.lost`) each such Bot is paused again, and until then nothing of it
   starts; the file says so (`damaged`) until the last one is, over a restart too. The chats
   are on disk without what went
   before the record goes, and the resume drops once more what came in since, before it
   lifts the pause. What came in until the pause is off the disk goes too: the inboxes of the
   chats that are let go hand nothing in before they were read once more after it
   (`remote_ended.to_reread`). The Continue of one worker does the same for that worker. A
   resume or Continue whose request is cut before the stopped turns go on leaves them owed. A resume that a
   restart cuts leaves those stopped turns named in the pause file (`cards_wait`), so the next
   press still sends no card from before the restart that the owner did not choose. While an
   end is applied, or a worker of any chat the Bot had still runs or will start a turn by
   itself, the kept store of a deleted Bot, and with it its chat, is not handed to a new one
   (409); the hand-over later deletes the old pause, so the new Bot is not born paused.
   Pinned by `test_remote_woken.py`, `test_remote_end_stages.py`, `test_remote_ended.py`,
   `test_remote_end_counts.py`, `test_remote_release.py` and `test_member_memory_adopt.py`.

Three limits the owner accepts by making one. `responses:write` alone reaches every tool the
owner approved in advance, a Bot's Trust included, which can include reading files and opening
web pages, so what a Bot can read may leave the machine. While YOLO is on, whoever holds the
credential can have nearly every tool used without asking; so it should have the fewest scopes
and the shortest time that do, and be revoked when unused. With `responses:write` and `approvals:answer` together, the program
can allow its own turns' tools. `approvals:answer` reaches every approval that waits here,
also the start of a sub-agent or a workflow in the owner's own chats (with no dashboard
or Slack to show it, that start is refused and never listed); what it let start goes on after a revoke. Pinned by `test_crew_api_owner_remote.py`.

`test_crew_api_owner_remote_table.py` holds one row for every request field of every listed route:
the value sent and the answer. It checks the rows against the RFC's scope table, the contract and
the real routes, so a route or a field added without a row fails. A Bot field added to the contract gets a 403 row by itself.

Each refusal writes a `denied` row with operation `entry_gate` and answers in the
Crew API error shape. Pinned by `test_entry_gate.py`, which reads the Owner routes
from the registered route table; `test_crew_api_forwarded_headers.py` pins that, on
the gateway's own port, a forwarding header, a header naming a person (such as
`X-Forwarded-User` or `X-Kiro-Entry-User`) and an `x-kiro-relay-*` header a client
wrote, with no handover credential or a guessed one, leave a request without a
credential at 401 and leave a bearer's subject unchanged, and
`test_a_header_naming_a_person_changes_no_identity_on_either_port` pins the same for
`X-Kiro-Entry-User` on the entry port too. A relay handover is a separate path
([Relay-delivered requests](#relay-delivered-requests)): Crew trusts
`x-kiro-relay-user` only on a request its own relay client handed over.

#### Trusted-front port: a front that authenticates the person itself

Some deployments run their own authenticating service in front of the gateway: an
identity-aware reverse proxy, or a web backend that already holds the person's
session. `KIROCREW_TRUSTED_FRONT_MODE` (`off` or `signed`; unset is `off`)
and `KIROCREW_TRUSTED_FRONT_PORT` give that front a port of its own
(`dashboard/trusted_front.py`). A request is a trusted-front request because of the
socket it arrived on (`TrustedFrontGate.owns`: the port and an address the listener
bound), never because of a header. No Crew token, cookie or internal secret is
read for it. The port admits the owner whom the front's credential names, as
the edition's verifier (`PlatformContext.front_verifier`) reads it; the public
Default verifies nothing, so there the port admits no caller.

The port is for who the front is; the credential is for who the person is. Any
program on this machine can connect to the port, commands an agent runs and app
backends included, so nothing a request says without a verified credential admits
it. The port binds loopback only.

Settings. They are environment variables, read once at gateway start
(`trusted_front.load_settings`), because they describe the deployment; no config
key, Settings field or route sets them.

| Variable | Rule |
|---|---|
| `KIROCREW_TRUSTED_FRONT_MODE` | `off` or `signed`, matched exactly as written: no trimming and no case folding. Any other value is logged and read as `off`. An LTS build ignores it (`edition_locks.UNKEYED_LOCKS["trusted_front"]`) |
| `KIROCREW_TRUSTED_FRONT_PORT` | Required with `signed`, except on an LTS build, which ignores the mode and reads no port: a whole number from 1024 to 65535 that is not the gateway's own port, `dashboard.entry_port` or the SSM listener's port. Anything else stops the start (`TrustedFrontError`), before any app backend is spawned |
| `KIROCREW_TRUSTED_FRONT_BIND` | The one address to bind, a loopback address. Unset binds both loopback addresses, as the entry port does. Any other address stops the start. `KIROCREW_BIND` never widens this port |
| `KIROCREW_TRUSTED_FRONT_OWNER_SUBJECT` | What the front calls the owner, in the front's own namespace. Kept as written and compared byte for byte. Unset or empty refuses every request, before the verifier is asked, and is logged at start |
| `KIROCREW_TRUSTED_FRONT_ORIGINS` | Comma-separated browser origins the front serves the dashboard on. Each must be exactly an `http` or `https` origin (a scheme, an ASCII host and a port; the host holds only letters, digits, dots, hyphens and underscores, or is an address in brackets; no path, query, user name, port 0 or colon with no port after it) and none may be a name under `.apps.localhost` (an app's own web origin, which the app web origin router answers first) or a `kcr-` name under `localhost` (a relay viewer origin, answered first in the same way), or the start stops. One the `dashboard_origins` policy refuses, at the start or at a later policy refresh (`origin.withdraw_trusted_front_origins`), is logged and not trusted, and is still a name of this dashboard to the managed browser. Trusted only for a request on this port, never added to the shared `allowed_origins` |

Listener. `trusted_front.start` binds the port right after the entry port, through
the gateway's own `_bind_once`, and sets the gate before a site accepts a
connection. A staged start serves the port on the first stage's runner, and the
first stage answers only what arrived on its own port
(`FirstStage._on_another_port`): a request on this port waits for the whole
application, whose layer below decides it. A port that cannot be bound, or `[::1]:<port>` held by another process,
stops the start and leaves no listener and no gate. On Windows each listener of the
port gets a listener guard (`trusted_front.arm_listener_guards`), armed after the
entry port's and stopped before them: it rebinds a listener that one failed
`accept()` closed, sends no request of its own, and when it cannot rebind, or its
listener was closed before it was armed, closes the port's listeners until the
gateway restarts, which the log says. A known limit of a staged start on Windows:
the first stage arms the second loopback's guard before the entry port's and this
port's, and the cleanup still stops it first, so with either of those ports open its
handler, stopped, stays on the event loop until the loop closes; it starts no check
and passes each report on. The port opens in the regular
and the headless `kirocrew gateway`; the API-only server (`--slack-only`) opens
none. With no mode set (the variable unset, empty or `off`) the start imports
nothing of the feature, holds no gate and puts no layer in the chain.

The layer. `trusted_front_middleware` sits just inside the entry gate, outer to the
deny-audit boundary, the web origin routers and every barrier and auth layer. It is
in the chain only when the start put the port's gate holder on the app. On the port
it:

1. makes the request the rest of the chain serves: a copy that carries the mark
   (`origin.TRUSTED_FRONT_REQUEST_KEY`, read through
   `origin.is_trusted_front_request`), whose `request.remote` is `trusted-front`,
   which is no address, and which has none
   of the headers the verifier declares (`FrontVerifier.credential_headers`; a
   declaration the core cannot use names none). So no
   barrier, handler, app backend or log line reads them; their values are kept
   under a request key that token auth removes, and a request whose headers cannot
   be rebuilt without them is answered 400. On every other port these headers are
   left as they are and mean nothing.
   With that peer, `origin.is_direct_local_request` and `is_host_forwarded_request`
   are false, `is_proxied_request` is true, and every test of the form
   `is_loopback(request.remote)` reads the request as remote. A later copy of the
   request (`request.clone`) reads the socket's peer again but keeps the mark, so
   the three predicates and the update step-up's `_loopback_peer` read the mark as
   well, and every copy made inside the layer passes
   `origin.trusted_front_peer(request)`, which keeps the peer
   (`test_every_copy_of_a_request_inside_the_layer_keeps_the_peer`);
2. refuses a relay handover, which the relay client only ever sends to the gateway's
   own port;
3. refuses a header that authenticates a process on this machine
   (`limits.LOCAL_CREDENTIAL_HEADERS`), a path that is not in canonical form, a
   strict internal path, and the routes no remote caller reaches
   (`limits.remote_route_limit`: instances, Crew's local tokens and secrets,
   shutdown), and three routes that issue, end or disclose a credential
   (`_CREDENTIAL_ROUTES`, answered `trusted_front_local_credential`; that table
   leaves the first two open and holds the third): `POST /v1/crew/owner/grants`, whose client
   secret the entry port would honour long after the front's session,
   `POST /api/auth/logout`, which reads and revokes the Crew cookies it is sent and
   answers `Set-Cookie`, and `POST /api/security/redacted-value`, which answers a
   stored credential in plain text, as the secrets vault does;
4. requires `Host` to name the address the connection arrived on (`localhost` too
   when that address is loopback) or the host of a configured front origin, the port
   not compared (`origin.trusted_front_host_allowed`), so no app web origin and no
   relay browser origin is served here.

Origin, Host and redirect. For a request with the mark, `check_origin` (CSRF, the
WebSocket upgrades, auth refresh) trusts the configured front origins the origin policy permits and nothing
else. Its same-origin fallback, a loopback `Origin` equal to `Host`, does not apply:
behind a front `Host` is what the front sends, so the match proves no same-origin
page. Nor does its admission of a tag of a pod's own link, which names the
gateway's own port. `check_host` applies the rule in step 4, the host canonical redirect never
redirects, and `is_https_request` honours `X-Forwarded-Proto: https`. The CSRF
bearer exception does not apply: no bearer is read on the port. A request with no
`Origin` is refused by CSRF, since its peer is no loopback address. The shared
`allowed_origins` of the gateway's own port is unchanged. Two readers of that set
take front origins beside it: the managed browser's navigate gate takes every one
the deployment lists, those the origin policy refuses too
(`origin.trusted_front_origins`), and, on the port, the WakaTime sign-in callback
takes the trusted ones. The
navigate gate refuses them as this dashboard on every listener, and no listed
loopback spelling stands for one: a front origin whose host is loopback or the
unspecified address, in any spelling the gate reads as one of the two, has its port
refused under every listed loopback spelling (`localhost`, `127.0.0.1`, `[::1]`). A
listed host name on that
port is judged by its origin alone
(`browser_ops._own_origins`, `url_gate.NeverLocal`).
The navigate gate refuses a front origin for a route request and for an app's page
port. An app's port carries no other origin of the gateway: an app's in-gateway code
runs trusted and the navigate gate is no boundary against it
([browser.md](browser.md)). It carries the front origins so that the gate gives an
app's port the answer it gives a route request for them. In a started gateway every
app's browser SDK is built with the gateway's Application for that
(`build_app_context`, `gateway_app`), which the gate reads for these origins alone.
With no front origin configured, or for a caller that names no Application, an app's
port carries nothing.
On the port the WakaTime sign-in callback honours
an `X-Forwarded-Host` whose host is a front origin's host or a loopback name: the
allowed hosts are theirs and the loopback names every listener allows
(`build_allowed_hosts` in `dashboard/urls.py`). With no front origin configured no
forwarded host is honoured there, and with `dashboard.url` set none is read
(`wakatime._forwarded_host`, `wakatime._oauth_redirect_uri`).

Token auth. `token_auth_middleware(trusted_front=...)` decides a request that
carries the mark, or whose socket the gate owns, before the SSM gate, the direct
tailnet gate and the token flow (`trusted_front.admit`), so a chain built without
the layer still reads no Crew credential on the port. The response header policy
reads none either: `_embed_parent_port` names no parent for a request with the
mark, so a Crew token in its query or cookie adds no `frame-ancestors` origin
(`server_runtime/security_headers.py`). The bypass paths (static
files, the liveness probes, the SPA shell) are decided there too: a health check
uses the gateway's own port. It admits the request when the front verifier
accepts its credential and the verified subject is exactly the owner subject;
every other request is refused. An admitted request is published the way
the relayed owner of a personal Crew is (`kiro_relay/admission.py`): `user` is the
owner's dashboard subject (`relay_owner_subject`: `owner_id`, else `local-app`),
`app` is present and empty, `auth_token` is empty, `is_dashboard_user` is true and
`auth_from_query_token` false. So every owner gate decides for it as for the owner
at the machine, while every gate that asks for a local request refuses it. No
cookie is set on the response.

Token auth hands the verifier the declared headers the request
carried once each, and admits the request when its answer has a `subject` equal to
the owner subject byte for byte (`trusted_front._signed_refusal`). The answer is a
`VerifiedFront(subject, expires_at, issued_at=None)`; `subject` and `expires_at`
are read off it, so an edition may return that class or one of its own with those
two, and the port does not read `issued_at`. The interface is `FrontVerifier`:
`credential_headers()` and `async verify(headers, *, entry)`, nothing else. The
port passes `entry=FRONT_ENTRY_TRUSTED_FRONT_PORT` (`"trusted_front_port"`), so a
verifier can refuse a credential that was issued for another listener.
Every failure refuses, and nothing else the request says admits it:

- an unset owner subject, checked before the verifier is asked;
- no verifier in the slot, or a context that cannot be read;
- a declaration the core cannot use: none (the public Default declares none),
  `credential_headers()` raising, a name that is not a header name, or a
  header the core reads itself (`Host`, `Origin`, `Referer`, `Cookie`, `Expect`, a
  body, encoding or upgrade header, `Sec-WebSocket-*`, `X-Forwarded-Proto`,
  `X-Forwarded-Host`, a local credential header), or a header that is read or
  removed before the port's layer takes the credential off the request
  (`User-Agent`, `X-Request-Id`, `X-Session-Key`, `X-Session-Token`, a relay header);
- a declared header sent twice, or none sent;
- `verify()` raising, or not answering within `VERIFY_TIMEOUT_SECS` (5 s): the
  call is cancelled and not waited for, and an answer it gives later is not used;
- `None`, an answer without a `subject` or without an `expires_at`, a subject that
  is not a string or is not the owner subject, an expiry that is not a number, is
  not finite, is more than a float holds or has passed, when it is verified or when
  the handler is about to start.

An admitted response is closed when the credential expires (`_close_at`), or
`STREAM_CAP_SECS` (900 s) after it was verified when the verifier gave no expiry, so a WebSocket or event
stream ends with its credential and the page reconnects through the front. The
wait reads the wall clock every second (`_until`), so a suspended host or a clock
set forward does not move the end. The
watcher lives as long as the task aiohttp serves the request in, so a body sent
after the handler returned, a file download for one, ends with the credential too,
and on past that task while the transport still holds bytes of the response for a
slow reader.
The connection is dropped (`transport.abort()`), so what the server had not yet
handed to the socket is discarded, also while the transport is being closed
gracefully. Bytes the operating system has already accepted are outside the port's
reach and can still reach a slow reader after the expiry; on Windows the system can
accept a whole write at once. A credential that states no expiry ends 900 s after
it was verified, counted on a clock that a change of the system time does not move
(`platform_compat.deadline_now`): `admit` fixes that end when the verifier answers,
refuses a request whose handler would start after it, and hands the same end to the
watcher. The watcher of an earlier response on the same
connection ends when the next request is admitted, once that response has left the
transport. A watcher that is done leaves the registry of watchers (`_forget`), so
a closed connection is not kept. A watcher whose response the transport still holds at that moment
stays until the transport is empty or its expiry, and that expiry drops the
connection for the later request too; no byte is sent late. The dashboard's own WebSocket, `/api/ws`, is
first closed with code 4401 (`WS_CLOSE_CREDENTIAL_EXPIRED`) when nothing waits in
the transport: the page reads 4401 as a credential that ended and reconnects at
once (`website/src/hooks/websocket/relayClose.ts`), and the front presents its
current credential on that upgrade.
The next request on the connection is verified again.

Identity. The actor is `identity.trusted_front_principal`: the local operator's id
for that subject with provenance `trusted_front` (`Provenance.TRUSTED_FRONT`),
device `trusted-front`, transport `remote`. People records it as the local operator
(`_people_principal`), so the owner's entry does not flip between tabs. A gate that
requires `LOCAL_OPERATOR` refuses it: Kiro memory (`handlers/memory_kiro.py`),
invite management, and the personal-memory and shared-Crew checks read it as a
network caller. `crew_mode.viewer_via` answers `unknown`. Audit rows name it
`trusted-front` (`audit_actor`, with the `_via_proxy` suffix), and a bearer link
minted from it gets no lifetime (`_caller_bounds`). A Crew API card plan step that
`remote_route_limit` refuses answers 422 `capability_unavailable`, as for a relayed
owner. `GET /api/auth/me` answers `auth_method: "trusted_front"` with
`session_exp` and `refresh_exp` 0 and reads no cookie, so the page schedules no
token refresh. `GET /api/remote-control` answers `relayed: true` and
`PUT /api/remote-control` is refused with 403 `relay_remote_control_refused`, as
for a relayed owner: turned off through the front, Remote Control could only be
turned on again at the machine (`handlers/remote_control.py`).

| Refused on the port | Status | `code` |
|---|---|---|
| A request token auth does not admit | 403 | `trusted_front_refused` |
| A local credential header, a strict internal path, a relay handover | 403 | `trusted_front_local_only` |
| `/api/instances` and under it | 403 | `instances_disabled` |
| A local token, secret or credential route | 403 | `trusted_front_local_credential` |
| `/api/shutdown` | 403 | `trusted_front_shutdown_refused` |
| A path not in canonical form | 403 | `trusted_front_path_noncanonical` |
| A `Host` that names another address or host | 403 | `trusted_front_host` |
| A socket address that cannot be read, on any port, while the gate is set | 400 | `trusted_front_socket` |
| Headers that cannot be rebuilt without the headers the verifier declares | 400 | `trusted_front_header_invalid` |

Each body is `{"error", "code"}` with `Cache-Control: no-store` and no
`X-Auth-Required`, so the dashboard page does not try a token refresh.

Every site that tests a peer address as "this machine" is listed with the reason it
cannot take a request on this port for a local one in
`test/test_trusted_front_port.py` (`RAW_SITE_DECISIONS`), keyed by the same file
list the SSM listener's test keeps, so a new site fails until it is decided for both.
Pinned by `test/test_trusted_front_port.py`, `test/test_trusted_front_admitted.py` and
`test/test_trusted_front_signed.py`.

#### Direct tailnet listener: daemon identity instead of a token

A request whose LOCAL socket address is one of this machine's tailnet addresses
arrived on the direct tailnet listener (`tailnet_direct.DirectGate.owns`; the
listener exists only while `dashboard.shared_crew.tailnet_direct` is on (it is off by
default) and Tailscale runs). `token_auth_middleware(tailnet_direct=...)` decides
it before step 1, and no other request is affected: loopback, the unix socket and
`tailscale serve` run the steps above unchanged.

1. The TCP peer must be a tailnet address other than this machine's own (a local
   process dialling its own tailnet address is refused `self_connection`), with no
   forwarding header, and the
   daemon's `whois` of that peer `ip:port` must name a node and a user with a
   stable id. A `Tailscale-User-*` header is never read. Any failure is a 403
   (`code: tailnet_direct_refused` with a `reason`); there is no fallback.
2. Tailscale decides who reaches this machine, so every untagged person `whois`
   names is admitted while Shared Crew's set is installed (`shared_crew.access_set`,
   published through `tailnet_live_allowlist`); Crew approves nobody itself. A
   tagged node needs a `tag:<name>` entry carried over from the one-time migration
   seed of `dashboard.tailscale.allowed_logins`. With no set installed, an
   unreadable config allowlist admits nobody.
3. Strict internal paths and `X-Internal-Secret` are refused on this listener.
4. An app token (`?token=` claiming an app) runs the token flow so its scope holds.
   Any other token or cookie is ignored. The owner is the owner's dashboard subject
   (`owner_id`, else `local-app`) with `auth_owner_whois`, so owner-gated routes
   answer it (`dashboard.tailnet_owner`); `DELETE
   /api/shared-crew/tailscale/credential` and `DELETE /api/sessions` from it also
   need `X-Kirocrew-Confirm: irreversible`, else 428 `confirm_required`. Anyone
   else is the dashboard user `tailnet:uid:<id>`, which never matches the owner
   subject; that person is a Shared Crew teammate, whom the owner gate admits on
   every route but the Terminal's
   ([shared-crew § What a teammate may do](shared-crew.md#what-a-teammate-may-do)). Either way `auth_tailnet_direct` is
   set, `auth_token` is empty, no cookie is minted, the Shared Crew actor is the
   verified person, and `_caller_bounds` lends this listener no lifetime, so
   nobody on it can mint a bearer link.
5. `whois` is cached per `ip:port` (30 s, failures 2 s, bounded), asked again on
   every WebSocket upgrade, and repeated on an open WebSocket every 60 s; a
   failure or a different node key closes it.

The CSRF origin check still applies: the listener's own origins
(`http://<magicdns-name>:<port>` and `http://<tailnet-ip>:<port>`, and
`https://<magicdns-name>:<https-port>` when `tailnet_direct_https_port` is set) join
`allowed_origins` after the listener binds, so the `Host` barrier and `Origin`
check accept exactly those. Rules and platform status are in
[shared-crew.md](shared-crew.md) section 2.

#### `tailscale serve`: the owner needs no token

Under the Shared Crew preview with the direct listener on (`dashboard.shared_crew.tailnet_direct`),
`dashboard.tailscale.trust_identity` and a non-empty `allowed_logins`, the owner's own
request through `tailscale serve` is admitted without a token (`tailnet_serve_owner.admit`, an arm
of `_token_flow` before token extraction). All of these must hold, else the request
runs the token flow unchanged:

1. The loopback client is the Tailscale daemon, proved by the kernel
   (`tailnet_proxy_proof`) from the process that holds the socket, and `whois` of its
   single forwarded tailnet address names a login on `allowed_logins`, neither this
   machine's own address (a local process dialling its own MagicDNS name is not the
   owner's device; the direct listener's `self_connection`) nor a tagged node. Only
   macOS reads the holding pid (`proves_holder`). Linux reads the socket owner's
   uid, which any other process of that uid shares (a root TCP proxy relaying a
   client-written header), so the arm is off there and Linux keeps the token flow;
   so does every host with no proof (Windows).
2. That login is this machine's own Tailscale user: the gate's owner has a user id
   and the login equals the owner's case-insensitively. A forwarded peer carries no
   user id, so the login is the only comparison, as it is for every other decision on
   the serve path (the allowlist, session pins, a person's Shared Crew identity).
3. The operator opted in: `trust_identity` is true, the policy is fully readable
   (`identity_unknown` false) and the configured `allowed_logins` names the owner,
   whatever the live access set says. A degraded policy makes the token flow
   stricter and grants nothing here.
4. No `X-Internal-Secret`, no query or cookie token claiming an app, no bearer on
   any path (a programmatic client's credential, as on `/v1/chat/completions`; the
   dashboard never sends one) and no `?token=` on a Crew API (`/v1/`) path, whose
   rules stay its own. A strict internal path (an agent tool's leg) never takes the
   arm; a mixed one (`/api/chat`, `/api/models`, ...) does, in the loopback branch
   before its cookie check.
5. The connection reached the gateway through serve's HTTP handler. A raw TCP
   forward (`TCPForward`, from `tailscale serve --tcp`) passes the client's own
   `X-Forwarded-For` through, so a tailnet peer could name the owner's address.
   The first request of each connection reads the daemon's `serve status` for a
   forward to the port the gateway bound, and the daemon's `status` for this
   machine's current addresses, login and user id (about 30 ms; a status with no tailnet address counts as unreadable). A definite answer
   is kept for that connection, which keeps the nature it was accepted with; a
   forward, or a read that fails, leaves the request to the token flow, and a failed
   read is asked again on the next request. A node that runs the Tailscale SSH server (`Self.SSH_HostKeys` in the status) is
   treated the same way: `ssh -L` relays raw bytes to loopback from the daemon. The arm
   cannot tell a connection serve's HTTP handler accepted from one that was already open
   when a forward was removed, so Crew never creates a TCP forward to its port and the
   operator must not add one. The owner's login, user id and the
   machine's own address are therefore the daemon's current answer, not the gate's
   start-up snapshot (`tailnet_serve_owner._machine`).
6. The request carries no sign-in link (`?token=`) and no session cookie that
   validates. A link or a valid cookie stays with the token flow, which exchanges
   the link and bounds what the session may mint (`/api/auth/mobile-link`); the
   check runs only for a peer that otherwise qualifies, so an install without the
   arm validates each credential once. A stale link in the address bar therefore
   gets the token flow's refusal, and the bare URL signs the owner in.

The request then takes the direct listener's owner shape: the owner's dashboard
subject with `auth_owner_whois`, `auth_tailnet_direct` set (`auth_method:
tailnet_direct`), `auth_token` empty, no cookie minted, the Shared Crew actor the
serve-attributed owner, and `_caller_bounds` lending no lifetime so a token-free
request cannot mint a bearer link. `DELETE /api/shared-crew/tailscale/credential`
and `DELETE /api/sessions` need `X-Kirocrew-Confirm: irreversible`, else 428
(`tailnet_owner.admit_owner`, shared with the direct listener).

Because nothing is stored, the session cannot expire, be rotated or end at a gateway
restart. An open WebSocket or event stream is re-verified every 60 s like the direct
listener's (`tailnet_serve_owner.run_with_reverify`): a peer the daemon no longer
names as the owner, or cannot name at all, or a machine the daemon cannot be
read for, loses the connection.
Every device signed in to the owner's Tailscale user is the owner, including a lost
unlocked phone, which is the trust this arm adds. Pinned by
`test_token_auth_serve_owner.py`.

#### Link re-exchange is deliberately allowed (the link is not single-use)

Presenting the same `?token=` link again within its link click window succeeds, and each presentation re-exchanges it for a fresh session cookie bound to the presenting peer (`test_link_token_still_reusable_via_query_param_after_exchange`; `test_url_token_exchanged_for_distinct_session_cookie`). This is deliberate: remote-instance iframes re-derive `/?token=` on navigation, and self-nudge polling re-opens the same URL, so refusing the second presentation would break both.

What the exchange *does* guarantee is that the link never becomes the long-lived
credential. The cookie is a separate token with its own nonce, and the link's
nonce is added to `RevokedNonceStore` at exchange, so a link captured from Slack,
a log, or browser history cannot be replayed as `mc_token_{port}` on the cookie
path (`use_session_exp=True`, which does consult the denylist). The link path
(`use_session_exp=False`) does not consult it, which is what keeps re-navigation
working.

The residual exposure is therefore bounded by the 5-minute window: an observer who
sees the URL inside that window can exchange it for their own session, pinned to
their own peer. Two consequences follow, and both are accepted:

- The window — not single-use — is the bound on link replay.
- Deployments that need identity as a second factor must put one in front of the
  origin (for example an alias-scoped tunnel allowlist), because the link alone is
  a bearer credential for those 5 minutes.

The browser auto-open hand-off is one local channel inside this residual. On
Linux, each auto-open (the gateway's startup link, the LTS sign-in screen, and
`kirocrew cloud connect`, which `kirocrew cloud launch` ends in) passes the link
to Python's `webbrowser.open`, which starts a launcher such as `xdg-open`, or the
browser itself, with the link as a command-line argument. The link is then in the
launcher's process arguments, and, when that open is what started the browser, in
the browser's for as long as it runs. Other accounts on the host can read process
arguments unless `/proc` is mounted with `hidepid`. The same 5-minute window
bounds it. A gateway or `cloud connect` link redeemed this way is a full owner
session with its refresh chain; the sign-in screen's link reaches only that
screen, and its session ends when the screen's process exits (the `boot` claim).
The switches that turn auto-open off are `--no-open` and
`dashboard.auto_open_browser` for the gateway and the sign-in screen, and
`KIROCREW_NO_BROWSER` (or `cloud connect --no-browser`) for `kirocrew cloud`;
the desktop app's sign-in fallback opens the browser whatever they say. How to
avoid it on a shared host is in the security model's
[posture guide](../../../src/kiro_crew/docs/security-model.md#choosing-a-posture-for-your-host).

On Windows the same auto-opens go through the same helper
(`browser_open_with_user_lookup`). It calls `webbrowser.open` in the calling
process, or in a child Python that gets the link on stdin and not on its command
line. On Windows `webbrowser.open` by default passes the link to
`os.startfile`. What Windows then does with it was measured once (#58293), on
Windows 11 with Chrome as the registered browser and not yet running: Windows
started the browser, the browser's main process had the link on its command
line, its child processes did not, and the test that started the browser read
it there. No other browser was measured, and a read from a second account was
not run; on that host an unelevated session could read the command line of 1 of
the 275 processes that other accounts owned. The 5-minute window bounds a
Windows link in the same way, and the same switches turn the auto-open off.

Making the link single-use was considered and not adopted (a maintainer
decision). For the gateway's startup link the cost is the printed link: a
gateway started in a terminal prints the same link that auto-open hands to the
browser (`dashboard/start_announcement.py` builds one `dashboard_url` for both), so consuming
it on the first exchange would refuse the printed link when it is opened in
another browser or profile inside the window. Single use would also not stop
a reader who redeems the link first: the owner's own browser
would be the one refused. No hand-off that keeps the link off the launcher's
command line was found that works with a snap-confined browser and adds no step
for the user. `try_consume` is the primitive a single-use link would use.

#### Liveness / readiness probes (rec #6)

Three unauthenticated probe endpoints sit on the token-bypass boundary because
orchestrators / load balancers carry no auth cookie. Each returns only fixed,
low-cardinality markers — no paths, ids, counts, secrets, or user/session
content. **Security-boundary contract:** operators who bind the gateway to a
non-loopback interface accept anonymous service-presence and coarse lifecycle
disclosure on these paths. Their bypass membership, exact remote liveness
payload, and readiness 200/503 status plus `ready` boolean are a stable public
contract pinned by
`test_public_probe_contract_frozen_minimal_anonymous_surface_and_statuses`;
changing them requires an explicit public API/security migration. Other
readiness fields are privacy-bounded diagnostics, not frozen contract keys;
they may be added, renamed, or removed as internal checks evolve.

- `GET /api/health` / `GET /api/live` — **liveness**: 200 whenever the process
  can serve HTTP. Anonymous non-loopback callers receive only `{ok: true}`.
  Direct-local callers additionally receive `app` + exact `version` for the
  desktop production/nightly cross-app guard on the shared loopback port. Stays
  200 after shutdown is requested and until the HTTP server exits.
- `GET /api/ready` — **readiness**:
  - *Startup* → connection failure before bind is the external not-ready
    signal. A staged start binds before most of the gateway is loaded
    ([slack-gateway](slack-gateway.md#the-staged-start)) and answers 503 from then on, once its
    credential is published. After bind, `DashboardState.ready` remains false and the endpoint
    returns 503 while the chats on screen come back, and channel relaunch, tunnel
    setup, and other post-bind initialization finish.
  - *A page can open* → that 503 carries `page_ready: true` from the moment a page
    opened on this machine can sign in and has saved chats to list
    (`dashboard/page_open.py`): every listener's credential is published and the saved
    open tabs are known, with the restore still to come. A staged start says it once its own
    list has a session. The desktop app ends its
    first-load wait on it. It is left out in a home with no saved tabs, whose page
    waits for 200, and once a shutdown was requested. Because it says that the home
    has saved chats, only a direct-local caller with an allowed Host gets it: a remote
    or proxied caller sees the plain 503. It is a diagnostic field, not part of the
    frozen contract.
  - *Serving* → `DashboardState.ready` is set at the same boundary the
    boot-to-ready metric is measured at; the endpoint then returns 200 while required state is
    wired and no shutdown has been requested.
  - *Chats still coming back* → from the accept until every saved chat has its slot, 200
    included, the answer carries `restoring: true`, so a script that needs every chat can
    wait for the end. Only a direct-local caller gets it, for the reason above, and it is a
    diagnostic field too.
  - *Shutdown requested* → 503 with `shutting_down: true` as soon as
    `shutdown_event` is set, while liveness remains 200 until server exit. The
    endpoint does not itself impose or promise a minimum load-balancer drain
    delay.

#### SPA Shell Bypass (cold-start recovery)

The dashboard is a single-page application (SPA): the browser loads one static
HTML shell (`index.html`) once, then client-side JavaScript handles all
navigation.

**Summary:** after the access token expires (e.g. the laptop was off all
weekend), the browser requests `GET /` with no token. Instead of a dead-end
403, the middleware serves the static, secret-free SPA shell so the React app
can boot and silently refresh its own session. Only the shell HTML goes out
unauthenticated — all data stays gated.

**How it works:** any `GET`/`HEAD` request that `_is_spa_shell_request` (below)
accepts is treated as a client-side
SPA navigation, and the middleware serves the shell **directly** (an injected
`spa_shell_handler`, i.e. `handlers.index`) — it does **not** fall through to
the matched route handler. The booted app then runs its cold-start
`GET /api/auth/me` → `POST /api/auth/refresh` recovery using the 30-day refresh
cookie. Without this, the refresh JS never loads and the app can never recover.
If `index()` cannot read the static bundle, its `FileNotFoundError` fallback
body (`_DASHBOARD_HTML_NOT_FOUND` in `dashboard/page_files.py`) is likewise static and
secret-free, honoring the same unauthenticated cold-start contract.

On a `gateway --headless` app, `start_dashboard` sets `HEADLESS_KEY` before
constructing the middleware chain. Token auth and the LTS gate both receive
`spa_shell_handler=None`, so neither sign-in fallback serves the dashboard.
The final, non-API branch of `_deny` returns 403 JSON
`{"error": reason, "code": code or "forbidden"}` with `X-Auth-Required: true`
instead of the sign-in page. The `/api/` and Crew API branches are unchanged.
SSM refusals likewise return JSON on a headless app without changing their
status, headers or admission checks. A headless gateway starts no direct tailnet
listener, so the direct-tailnet refusal page never answers it; the closed LTS gate already
returns 403 JSON `lts_gate_closed` when it has no shell callback.
An ordinary gateway and the reduced `--slack-only` server keep their existing
sign-in responses. App windows, artifact and sandbox documents, vendor OAuth
completion pages and local authorization's plain-text waiting page are separate
from the dashboard and retain their own handlers.

**One predicate, no drift:** `_is_spa_shell_request` in `token_auth_paths.py` is the
single source of truth for "paths that are never the SPA shell". It combines
three exclusions:

- `SPA_FALLBACK_EXCLUDED_PREFIXES`: `/api/`, `/v1/` (OpenAI-compat data API),
  the static mounts (`/assets/`, `/static/`, `/sprites/`, `/vendor/`, `/fonts/`,
  `/app-assets/`, `/artifact-app/`, `/sandbox-doc/`), `/feature-videos/` and
  `/app-windows/` (app window pages, the missing ones included).
  `/apps/` is deliberately not in the tuple.
- `_APPS_SPA_EXCLUDED_RE` for `/apps/`: only `/apps/<name>/api/…`,
  `/apps/<name>/art/…` and `/apps/<name>/ui/…` have server handlers. Every
  other `/apps/` path (bare `/apps/<name>`, `/apps/detail/<name>`,
  `/apps/migrate/<name>`) is a React Router entry and gets the shell.

Both the auth middleware (this bypass) and the SPA fallback middleware in
`server_runtime/middleware_chain.py` call the same predicate, so they cannot
diverge. `test_no_get_route_outside_shell_exclusions` fails CI if a new data
`GET` route is ever added outside these exclusions.

Security invariants:
- **GET/HEAD only** — no state-changing method ever bypasses auth.
- **Default-deny** — the bypass fires only when a `spa_shell_handler` is wired
  AND the path is a shell navigation; it serves the shell **directly**, so an
  unauthenticated request never reaches any registered route's handler. If the
  handler is not configured, shell requests are denied like any other.
- **Shell only, never data** — `/api/*`, the `/apps/{name}/api/*` reverse
  proxy, and `/v1/*` (OpenAI-compat data API) still require a valid token; the
  shell carries no secrets.
- **Mint preserved** — a valid `?token=` is *not* short-circuited; it flows
  through the normal validate-and-mint exchange (steps 4–7).

#### State: in-memory vs. persisted

The **HMAC signing key** is loaded from (or created at) `<config_dir>/token_signing.key` (mode `0600`) by `token_secret.py` — it is **persistent**, not `os.urandom(32)` per process (that is only a can't-persist fallback). Signed access and refresh cookies therefore survive a gateway restart.

Inside the Linux agent sandbox the key is masked by an unreadable (mode `0`) empty file, not a readable one (`sandbox._CREW_UNREADABLE_MASK_LEAVES`). A data-home copy made from a sandboxed shell (`rsync`, `cp -a`, `tar`) therefore fails on the key with `Permission denied` instead of writing a 0-byte `token_signing.key` at the destination, which `token_secret` would never replace. The sandboxed uid owns that mask inode, so nothing may be able to `chmod` it back: the launcher creates it at mode `0` in a small tmpfs mounted over a fresh stage directory in the sandbox's own mount namespace (outside it the stage is an empty host directory, so no name in the shared tmpfs can be chmodded, swapped or redirected through a symlink), stays non-dumpable until that stage is out of reach (no `/proc/<pid>/root` or `/proc/<pid>/fd` path for another same-uid process), binds the file through its own descriptor, remounts the bind read-only (a `chmod` through the key path fails with `EROFS`), and then detaches the stage, or covers it with an empty stand-in where the container refuses the detach (the spawn refuses if the cover fails too). If the private tmpfs cannot be mounted, the launcher falls back to the readable empty mask with a warning. macOS denies the same read through its Seatbelt profile.

Mutable link-session state is encapsulated in `TokenStateManager`, a thread-safe singleton using `threading.Lock` (not `asyncio.Lock`, since token operations are called from both async middleware and sync CLI contexts):

```python
_SECRET: bytes                             # persistent HMAC key (token_secret.py)
_state: TokenStateManager                  # Singleton instance

class TokenStateManager:
    _nonces: OrderedDict[str, float]       # link nonce -> expiry (FIFO, max 50)
    _peer_bindings: dict[str, tuple[str, float, bool]]  # pin key -> (peer_key, exp, proxied)
    _consumed: dict[str, float]            # token -> exp
```

`TokenStateManager` bounds concurrent link nonces and evicts the oldest through `OrderedDict.popitem(last=False)`; a successful nonce check refreshes that nonce's eviction position. This allows multiple browser tabs and `kirocrew token` invocations without unbounded link-state growth (`token_auth.TokenStateManager`).

The in-memory `TokenStateManager` (link nonces, IP bindings, consumed set) is cleared on restart, but this does **not** log users out: an established session cookie is validated on the cookie path (`use_session_exp=True`), which needs only a valid HMAC signature (persistent key) + unexpired `session_exp` + a current revocation generation + a nonce not on the persisted denylist + `kind=session` or a non-empty `app` claim — it never consults the in-memory link-nonce set. Identity-persistent `require_peer` cookies additionally prove the original device with their signed `peer_key` before the hot pin is reconstructed; the deliberately fail-closed exception is a legacy claimless `require_peer` cookie, which must re-scan once because its original device cannot be recovered safely. Revoked-session state is durable: `RevokedNonceStore` persists to `token_revoked_nonces.json` (mode `0600`) and the revocation generation persists to `token_revocation.gen`, so a logged-out cookie stays dead across restarts while a restart alone (generation reloaded unchanged) logs nobody out. When `token_revoked_nonces.json` or `refresh_chains.json` exists but cannot be read (for example a Windows handle held without read sharing), the store does not read it as empty: access cookies or refresh rotations are refused, the file is not rewritten, a logout in that window answers 503 because its record is held in memory only, and the next check re-reads it, so the store recovers once the file reads again (`test_auth_store_unreadable.py`). A missing file still starts empty. Users can revoke a single session via `POST /api/auth/logout` (`revoke_access_cookie()`) or all sessions — access cookies and refresh chains — via `kirocrew logout` (`revoke_all_sessions_async()`, which bumps the generation both token kinds embed and check).

The denylist check never waits for the disk. `is_revoked` runs on the event loop
for every cookie request, while `revoke` writes `token_revoked_nonces.json` on a
worker thread (the link exchange and `POST /api/auth/logout` both offload it). The
store's dict lock is held for dict operations only; the file write runs under a
second lock that only writers take, and each writer snapshots the dict once it
holds that lock, so the last write to land carries every nonce revoked before it.
The rename goes through `atomic_write.replace_with_retry`: on Windows a scanner or a reader
holding the file for a moment fails a plain rename, and the record, a used sign-in link's
among them, would be in memory only and gone at the next start. A hold that outlasts the
retry still leaves it there: this process refuses the credential, `revoke` answers False,
and the next write stores it.
A write that takes seconds, as a new file does under on-access antivirus scanning,
therefore delays only the request that revoked, never the loop
(`test_is_revoked_answers_while_a_denylist_write_is_stuck`).

The refresh store follows the same rule. `RefreshStateManager` is read on the
event loop for every `GET /api/auth/me` and `POST /api/auth/refresh`:
`validate_refresh_token` calls `degraded_reason` and `is_chain_revoked`, and the
refresh handler then calls `chain_peer`, `is_consumed` and `grace_replacement`.
`mark_consumed`, `revoke_chain` and `bind_chain_peer` write `refresh_chains.json`
on a worker thread. The store's dict lock is held only to snapshot the records
and to set the degraded mark; the staging, synced write and rename run outside
it. Writes stay ordered because every writer holds `_write_sequence_lock` from
its mutation through its write, so the last rename carries the newest state
(`test_refresh_checks_answer_while_a_rotation_write_is_stuck`). A refresh check
that arrives during a slow write answers from memory at once. The answer window
is deliberate: the rotated `jti` is reported consumed and the chain's peer bound
before the write lands, which fails closed whether or not it lands, but
`mark_consumed` installs the grace replacement only after its write succeeds, so
a same-IP replay during the window finds no replacement and is never handed a
pair whose rotation the caller then declines to publish
(`test_grace_replay_is_withheld_while_the_rotation_write_is_in_flight`). A check
sees the write's failure, if any, once the write has ended.

A duplicate that lands in that window is not reuse. `mark_consumed` records a pending
rotation `(jti, ip, done)` per chain in the same critical section that marks the `jti`
consumed, and removes it, then sets `done`, in the step that installs the grace entry or
rolls the mark back. When `is_consumed` is true and `grace_replacement` is empty, the
refresh handler calls `await_pending_rotation(chain_id, jti, ip)` through
`asyncio.to_thread` (bounded by `REFRESH_PENDING_WAIT_SECS`, never on the loop) and reads
the grace entry again: a rotation that landed serves the pair as a grace replay, and one
that failed, rolled back or outlasted the wait answers `503 refresh_state_unavailable`
(audit `rotation_in_flight`) without revoking the chain. Only the same `jti` from the same
address matches a pending record; a duplicate from another address or an older `jti` is
still judged as reuse and revokes
(`test_a_same_ip_refresh_during_a_rotation_write_never_revokes_the_chain`,
`test_a_different_ip_duplicate_during_a_rotation_write_still_revokes`,
`test_a_failed_rotation_write_clears_the_pending_record`).

If `token_revocation.gen` exists but cannot be read as an integer, both token
validators fail closed until the state is repaired. The gateway warning names
the exact file and advises deleting only that file to reset revocation state;
the warning also states the security consequence: resetting the counter can
re-enable unexpired sessions previously revoked by `kirocrew logout`.

A `kirocrew logout` never makes token validation wait for the disk.
`POST /api/logout` awaits `revoke_all_sessions_async()`, and only
`persist_next_revocation_gen()` (the base read, the temp-file write and the
rename) runs on a worker thread, under `_bump_lock`, never under the `_gen_lock`
every validation takes (`test_validation_reads_the_counter_while_a_bump_write_is_stuck`).
Back on the loop, with no await between, `publish_revocation_gen()` makes the
new value live (never lowering it) and the link, pin and consumed state is
cleared, so no loop handler sees a half-done logout and every pre-logout pin
still holds while the write is in flight
(`test_a_pin_stays_in_force_while_the_logout_write_is_stuck`,
`test_only_the_logout_write_leaves_the_event_loop`). A logout that resumes after a
newer one has published (its publish does not advance the live value) leaves the
state alone, so a pin bound since the newer logout stays in force
(`test_a_superseded_logout_keeps_the_pins_bound_after_the_newer_one`). The state is
cleared only when the logout advances the live value, so a failed write raises and
changes nothing, in `revoke_all_sessions_async()` and `revoke_all_sessions()` alike: the
live value and every pin stay as they were
(`test_a_failed_logout_write_raises_and_changes_nothing`). Each write builds on the
larger of the live value and the last value this process wrote, and reads the file
only when neither is known (the process is its only writer), so a logout that overlaps
another never writes at or below the value the first one has written but not yet
published, even when the file cannot be read
(`test_a_bump_builds_on_a_value_persisted_but_not_yet_published`,
`test_a_bump_never_writes_below_its_own_unpublished_write_when_the_file_cannot_be_read`).

#### App-token scope confinement (CWE-269)

**Who can mint one.** `validate_app_secret` first requires the owner-enable marker `<crew-home>/host-exec-grants/<name>` (`apps/host_exec_grants.py`), which only an owner-authenticated action writes (`enable_app`, a first owner `POST /api/apps/register`, and the next owner registration of a self-managed record carried over from a release that kept the secret in the app's folder) and every disabling write and uninstall revoke. The directory is a top-level crew-home leaf, sealed read-only in the sandbox, pre-created and no-follow, so no record written under the agent-writable `apps/<name>/` can mint a token for an app the owner did not enable. Only then is the secret compared with the gateway's own record, `member-records/app-secrets/<name>` (`read_app_secret`), which every sandbox masks; the agent-readable `apps/<name>/` holds no secret. An `apps/<name>/.app_secret` an older version left is never read, and a read never replaces it. Only the places where the app gets what the secret grants do: the backend spawn (`replace_legacy_app_secret`, delivered as `KIROCREW_PROXY_SECRET`), the load of an app's in-process hooks (`hooks_integration._prepare_hook_load`), and an owner registration (returned in its response). Code that runs in the gateway process holds no secret: its `AppContext.app_token()` mints the same app token behind the same owner-enable marker (`issue_in_process_app_token`), audited as `app_token_exchange` with source `app_context`. Both mints, and the exchange's re-check after its body read (`app_crew_api_token.still_this_install`), also require the rule every request with an app token applies (`app_token_cutoff`: the install record says the app is installed and on, and no owner disable stands), through one helper, `app_token_mintable`; so an app whose folder is gone or whose record cannot be read gets no token, the refused exchange answers the same 403 a turned-off app gets, and the refusal reads only, so nothing is revoked or written and the next mint after a repair succeeds (`test/test_app_token_mint_matches_use.py`). Both mints refuse an app named `local-app` or `local-startup` whatever its marker: an app token's subject is the app's name, and those are the local owner's own subjects, which the owner check admits when no owner id is configured. Both names are reserved app names (`apps/manifest_names.py`), so only an app installed before the reservation can carry one. The app-scope check re-reads the marker on every request (off the event loop), so a disable ends an existing token's API grants at once. An app enabled before the marker existed cannot mint until the owner enables it again. A self-managed app registered by a release that kept its secret in the app's folder gets the marker from its next owner registration instead, when its record has no stored secret, the upgrade's one-time import sealed its grant set, no owner disable stands, and governance permits the app. A record planted after the upgrade under a name with no sealed set does not qualify, and neither does one this route registered, which has a stored secret.

**The Crew API audience.** The same exchange, with the body `{"audience": "crew-api"}`, answers instead, while the `installed_app_crew_api` feature preview is on, a 5-minute Crew API access token of the App's installed grant (off, the exchange reads no body and answers the App Kit token exactly as before; `dashboard/app_crew_api_token.py`; app-kit-platform, "An installed App calls the Crew API with a grant the gateway made"). The secret is checked first, as above. Before reading the body, the exchange captures the install identity from that validated secret. Before signing, `access_token` requires the grant's recorded install to match both that identity and the current install. A mismatch answers 403 `crew_api_grant_missing`, so a reinstall during the body read gives no token for the replacement install. A request with no body, what every App Kit client sends, asks for the App Kit token and its body is not read. An App Kit token asked for while the preview is on is checked the same way after the body read: the App must still be on and still the install whose secret was presented, or the answer is 403 `invalid secret`. The identity is never logged or returned. The preview is on by default. Only a body that is a JSON object of at most 1 KiB whose `audience` is exactly `"crew-api"` changes the answer: every other body (empty, too long, not JSON, not an object, no `audience`, another value) gets the App Kit token exactly as before, which that App could get with an empty body anyway. An App with no live installed grant is 403 `crew_api_grant_missing`, one whose grant is paused 403 `grant_paused`. No refresh token is issued. `AppContext.crew_api_token()` mints the same token in process behind the same owner-enable marker (`issue_in_process_crew_api_token`). Both are audited as `app_token_exchange` with `audience=crew-api` in the row's resources, never with the token.

Installed token issuance, verification, Bot visibility and turn admission share
`local_authorization._effective_scopes`: stored scopes intersected with the live
manifest's declaration and the owner's current approval. A failed lifecycle write
cannot preserve a withdrawn scope. An unreadable manifest or approval, or an open
update tree swap, gives no effective scopes, and so does a grant made for an earlier
install of the App's name; no token is issued for such a grant, and its earlier token
verifies as paused, with the grant's own stored scopes, which reach only its own view. Issuance then returns a token with an
empty scope set, and scope-gated requests and new Bot turns are refused. A turn already
running on such a grant is ended when its App is off or reinstalled, or when the
approval, read and settled, keeps none of the grant's scopes (app-kit-platform, the
running-turn sweep); an approval that cannot be read or an update in flight ends none.
The stored grant
is unchanged, so access recovers when approval is readable again. This rule does not
change local (non-installed) grants.

**A refusal repeated is counted, not written again** (`dashboard/app_token_denials.py`). A refused exchange at `POST /api/apps/<name>/token` starts a streak. The request has no `X-App-Secret`, or `validate_app_secret` rejects its secret. The streak key is the app name, the reason and `forwarded`. The first refusal of a streak writes its `app_token_exchange` `denied` row. Each later refusal in the streak is counted and writes no row. Each 300 s window that counted a refusal writes one summary row. That row has the same operation, outcome, source and error, `resources` `repeated <n> times`, and `metadata.repeated`, `first_at` and `last_at`. A window with no refusal ends the streak.

Every refusal at the secret check gets the same 403. The body has `code` `missing_secret` or `invalid_secret`, its `error` and `hint`, and `retryAfter` 60, and the header is `Retry-After: 60`. The route needs no dashboard token, thus the answer must not change with what other callers sent. A 429 for a repeat can show a caller that someone else was refused, or that the real app signed in since. The streaks decide only which refusals are written. `refuse` marks a counted request with `origin.mark_audit_counted`, key `origin.AUDIT_COUNTED_KEY`, and both chains' `sel_audit` then write no request row for it. The first refusal and a grant keep their request rows, and `sel_audit` still records an exception.

Only a warm SEL singleton counts, as `sel_is_warm` tells. On a cold SEL each refusal writes its own row on a worker thread and counts nothing. A cold `sel()` runs its blocking file setup on the calling thread. Thus that write runs the setup off the event loop before `sel_audit` writes its request row. A setup that fails leaves SEL cold, and the next `sel()` runs the setup again. Thus on a cold SEL both chains' `sel_audit` also write the request row on a worker thread, as `_audit_denied` does, for every request that they record. SEL does not go cold again after it is warm. Thus a summary write from a refusal, a grant, the timer or the exit only puts its row in the queue.

A minted token ends the streaks of its name and writes their pending summaries before the row of the App Kit or Crew API token. A valid secret that is still refused, for a paused Crew API grant, ends no streak. The check after the body read refuses when the App was turned off or reinstalled during the read. That check is not counted. It writes its own row and answers 403 with no `Retry-After`, as before. The secret check comes before the streak, thus a corrected secret gets a token at once, and wrong secrets from another caller cannot lock the app out.

`app_token_denials.install` connects `app_token_denials.close` to every planned end of the process. `close` writes the pending summaries and stops the counts. A normal shutdown runs it from `on_cleanup`. The in-place restart and an exit whose shutdown ran out of time skip that hook, run it from the pre-exec seam `pre_exec_stops`, and then drain the SEL queue. The owner's `/kirocrew restart` runs it before its own drain. `install` adds no `on_startup` hook, thus the refusal audit adds no work before the socket accepts requests.

The routes serve until the process ends. Thus a refusal after that write gets its own row like a first refusal, and the exit drops no count. The in-place restart drains SEL after its half-second pause, thus the row of a refusal during the pause gets to the log. A row in the queue after the last drain of an exit ends with the process, on this route or on another route. An exit drain that ends at its deadline loses the summaries in the queue, as it loses every other row in the queue. Only a crash or the second-signal force exit loses counts, at most one window of them.

The name comes from the URL, thus a caller can send a new name with every request. Each name gets its own key while the streak table holds fewer than 1,024 keys. The longest name that an installed app can have is 128 characters, `APP_NAME_MAX_LENGTH`. A longer name is counted under the fixed name `OVERLENGTH_KEY`, `(name over 128 characters)`, so no cut of it shares the streak or the summary row of a real app. No grant ends the streak of that fixed name, and it takes a key under the bound like any new name. A name sent one time keeps its key for at least one window, and only a grant of that app removes the key sooner. Thus in a 300 s window at most 1,024 names write a first row under their own key, plus one for each key that a grant removed. No bound removes or changes a live streak.

At the bound, a new name first ends the streaks whose last refusal is one window old, and each of them writes its pending summary. If no streak ends, the new name is counted under the fixed name `TABLE_FULL_KEY`, `(refusal table full)`. That summary records that the table was full, and it does not carry the names that it counted. The bound admits the fixed name, thus the table holds at most 6 more keys, which is 2 reasons times 3 `forwarded` values. Each fixed name is a member of `_Bucket`, and a name from the URL is always a string. Thus a caller that sends a label as the name gets the key of that name. Only the summary of a fixed name has `metadata.bucket`, which is `table_full` or `overlength`.

**A scope refusal repeated is counted the same way** (`app_token_denials.scope_refusal_counted`, called by `_enforce_app_scope`). An app that polls a route its owner has not approved is refused on every poll, and each refusal wrote two rows, `app_scope_check` and `dashboard.token_auth`. The streak key is the app name of the verified token, the reason `app token out of scope`, `forwarded`, and the method and path. The first refusal of a streak writes both rows as before. Each later refusal writes neither and marks its request counted, so a request audit around the check adds no row either. The method is in the key, so a refused `DELETE` never joins a refused `GET`'s count. Each 300 s window that counted one writes one `app_scope_check` `denied` row with `source` `token_auth`, `resources` the path, `error` the reason, `forwarded`, and `metadata.repeated`, `method`, `first_at` and `last_at`. The window, the timer and the exit writes are the exchange's. On a cold SEL nothing is counted, and each refusal writes both rows on the calling thread, as before this counting. Four rules differ. A minted token ends no scope streak, because an app can mint a new token after each 403 (`release` ends only exchange streaks). A new key that finds the table full is not counted, and neither is a path longer than `MAX_COUNTED_PATH`, 1,024 characters, a method longer than `MAX_COUNTED_METHOD`, 32 characters, or an app name longer than `APP_NAME_MAX_LENGTH`: each of their refusals writes both rows. Scope keys and exchange names share the table's bound, so scope keys can fill it, and a new exchange name is then counted under `TABLE_FULL_KEY`, as it is when exchange names fill it. No scope key is ever counted under a fixed name. The allow or deny answer is decided before the count and never depends on it. Every scope refusal, first or counted, has the header `Retry-After: 60` and the body it had before. An internal caller's refusal (`request["internal_auth"]`: an app backend, or an app's managed session whose handler checks the scope, as `PUT`/`DELETE /api/mcp/servers/{name}` does) is never counted: it writes both rows, and the request audit keeps its row filed under `<caller>:<app>`, so no repeat of it is folded into the app's own client streak. A scope refusal is counted only once an application has run `app_token_denials.install`, which wires the exit writes. Every application that mounts the token check installs it: the dashboard (`routes.system`), the headless server (`api_entrypoint`) and the LTS sign-in app (`lts_signin_gateway.build_app`, whose runner cleanup is a normal sign-in's shutdown). The staged start's first stage never answers an app's token (`FirstStage._mine`). In a process with no install, each scope refusal writes both rows.

The in-tree client, `kirocrew_client.client._exchange_app_token`, holds its next exchange after a refusal. The hold is the `Retry-After` in seconds, at least 1 s that doubles to 30 s, and never more than 300 s. The client reads only delta-seconds, thus an HTTP date or another value adds no wait. A refusal that arrives late never makes a hold shorter. An exchange that the client sent and the Gateway refused raises `AUTH_EXPIRED` for every status, as before. Only an exchange that the hold stops before the client sends it raises `RATE_LIMITED`. A grant does not change a hold, thus a late grant cannot clear the hold of a later refusal. Each exchange and each refusal first removes the idle holds, thus the key of a replaced secret goes when its hold is idle. Clients on several event-loop threads share the holds, and one lock, `_exchange_holds_lock`, guards each read and update.

An **app token** (payload carries a non-empty `app` claim, minted by the `X-App-Secret` exchange at `POST /api/apps/<name>/token`) must not have the same reach as a dashboard-user token. `_enforce_app_scope(request, app_name, path)` applies least privilege, **deny-by-default**:

- An app token may access **only** (1) its **own namespace** — `/apps/<name>/...` and `/api/apps/<name>/...`, matched on a path boundary so app `foo` cannot reach app `foo-bar`, less any exact entry the app's host-grants row holds for its owner (`builtin_host_grants.held_api_entries`, the live row's `owner_held_api_entries` or a pin row's), which `app_token_path_allowed` refuses ahead of that admit until the allowlist read below shows the owner's approval, and refuses when that read fails; while the pin rows cannot be read, an app a pin row could name keeps only the paths of its namespace that allowlist names ([app-kit-platform](app-kit-platform.md) § 34) — and (2) the API path prefixes the app declared in its manifest `permissions.api` allowlist (`_app_api_allowlist`, cached ~30s; any load failure returns an empty tuple → confined to its own namespace only; entries an update added stay out until the owner approves them, see `approved-grants.json` in app-kit-platform §13). Everything else is a 403 with an `app_scope_check` SEL audit event.
- On an `/api/` path the 403 body says why and what clears it (`app_scope_refusal.py`): `code` is `app_disabled` when the owner-enable marker is gone (the prime and the allowlist read both record it, and it outranks every other cause), `app_permission_not_approved` when a declared entry the owner has not approved covers the path, `app_permission_not_declared` when no declared entry covers it, and `app_permission_unavailable` when the grant could not be read or an update is swapping the app's files. `error` holds the cause and the steps in text the app can log; for the first three codes that includes the app's page (`/apps/detail/<name>`) where the owner clicks "Enable" or "Approve new permissions", and `pending_approval` lists the held-back entries that cover the path. The wording reads only what the allowlist read stored beside its entry under the same timestamp (`_app_grant_facts`, filled by `_read_grant_facts` through `apps.manager.held_back_app_grants`), so the refusal path reads no disk, and a failure there never changes the allowlist. Any other path keeps `_deny`'s sign-in page with its fixed reason, because that page quotes the reason unescaped.
- It is enforced in **every** middleware branch that admits a token (the normal cookie/query-param flow and the cross-app `/apps/<other>/api` reverse-proxy re-check) — otherwise an app token could reach a mixed internal path (e.g. `/api/chat`, `/api/spawn`) with no app identity set and be mistaken for the dashboard user (privilege escalation).
- It is a **no-op for dashboard-user tokens** (empty `app` claim), which bypass the gate entirely.
- The internal-secret branch publishes the app it derives from the calling session (`derive_caller_app`) for the ownership checks and does not apply this scope. PUT and DELETE `/api/mcp/servers/{name}` apply it in the handler (`handlers/mcp.py` `api_mcp_server_detail`): an attested internal caller whose session belongs to an installed app gets the same 403 and `app_scope_check` row as that app's token. A local grant's claim (`local-grant:<id>`) has no `permissions.api` and is not held to one.

### 2. `urls.py` / `origin.py` — Dashboard URL & Bind Address Resolution

Location: `src/kiro_crew/dashboard/urls.py` (the request-independent helpers, a
stdlib-only leaf) and `src/kiro_crew/dashboard/origin.py` (the per-request origin
checks, which also re-exports the `urls.py` helpers so existing imports keep
working).

Together they centralize dashboard URL parsing, bind-address resolution,
origin-set construction, and per-request origin validation. Shared by
`server.py`, `ws.py`, `gateway.py`, and `allowlist.py`.

Key functions (in `urls.py`):

```python
def parse_dashboard_url(url: str) -> tuple[str, int]: ...
    # Parses 'dashboard.url' config into (hostname, port)
    # KIROCREW_PORT env var always overrides port

def is_local_only(dashboard_host: str, slack_connected: bool) -> bool: ...
    # Determines bind address and CSRF origins (not token auth; ordinary loopback requests remain token-gated by token_auth_middleware, as test_loopback_requires_token verifies)
    # Always True in the public build; False only behind a managed proxy
    # (devspaces_proxy_url), and there is none in OSS

def bind_address_for(local_only: bool) -> str: ...
    # "127.0.0.1" if local_only, "0.0.0.0" otherwise
    # KIROCREW_BIND (env) overrides the bind ADDRESS only, e.g. 0.0.0.0 inside a container

def resolve_dashboard_host(local_only: bool, configured_host: str = "") -> str: ...
    # Returns hostname for URL construction: the configured host if set,
    # else "localhost" for local-only mode (Safari and the macOS resolver
    # do not resolve *.localhost names)

def build_allowed_origins(port: int, local_only: bool, configured_host: str = "") -> set[str]: ...
    # CSRF origin allowed list
```

### 3. `!dashboard` Command Handler

Location: `src/kiro_crew/slack/handler_runtime/commands.py` → `_bang_dashboard`, dispatched by `_handle_slash_command` (re-exported by `slack/handler.py`)

Parses `!dashboard [duration]`, delegates to `allowlist.send_dashboard_link()`
(abbreviated body of `_bang_dashboard`):

```python
parts = cmd_text.split()
ttl = 3600
if len(parts) >= 2:
    parsed = parse_duration(parts[1])
    if parsed is None:
        await slack.post_message(channel, "Usage: `!dashboard [<N>h|<N>m]` …", reply_ts)
        return ""
    ttl = parsed

url = await send_dashboard_link(slack, user_id, ttl)
if url:
    await slack.post_message(channel, "🔗 Dashboard link sent via DM.", reply_ts)
else:
    await slack.post_message(channel, "❌ Failed to send dashboard link.", reply_ts)
return ""
```

### 4. `send_dashboard_link()` — Token URL Generation & DM Delivery

Location: `src/kiro_crew/slack/allowlist.py`

Generates the token, constructs the URL using the `urls.py` helpers, and DMs it to the owner (never posted in channels to prevent token leakage). Abbreviated; the real function also handles the opt-in tunnel URL (`slack.use_tunnel_url`):

```python
async def send_dashboard_link(slack, user_id, ttl=3600) -> str:
    session_ttl = min(ttl, MAX_SESSION_TTL_SECS)
    cfg = KiroCrewConfig.load()
    configured_host, port = parse_dashboard_url(cfg.dashboard.url)
    local_only = is_local_only(configured_host, True)
    host = resolve_dashboard_host(local_only, configured_host)
    token = generate_token(user_id, session_ttl)
    url = f"http://{host}:{port}/?token={token}"
    # DM to user with click window + session duration info
    # Log to SEL: operation="slack.dashboard_token", outcome="ok"
    return url
```

### 5. `server.py` Integration

`start_dashboard()` accepts `local_only: bool` and `configured_host: str`, builds the
barriers from the shared factories, and installs the chain
(`server_runtime/middleware_chain.py`):

```python
app.middlewares[:] = [
    make_route_latency_middleware(),
    card_turn_arrival_middleware,
    contract_refusals_middleware,
    relay_ingress_middleware(strict_internal_paths=_STRICT_INTERNAL_API_PATHS),
    relay_header_strip_middleware,
    deny_audit_middleware,
    host_canonical_redirect,
    host_validation_middleware,
    reject_compressed_body_middleware,
    no_cache_middleware,
    csrf_middleware,
    token_auth_middleware(
        internal_paths=_STRICT_INTERNAL_API_PATHS,
        mixed_internal_paths=_mixed_internal_api_paths(),
        local_only=local_only,
        spa_shell_handler=None if app.get(HEADLESS_KEY, False) else handlers.index,
        ...,
    ),
    sel_audit_middleware,
    card_turn_delegation_middleware,
    slot_ownership_middleware,
    spa_fallback,
]
_insert_lts_gate(app, spa_shell_handler=None if app.get(HEADLESS_KEY, False) else handlers.index)  # nothing in an oss build
# appended before runner.setup(): _workflow_ready, _crewmate_prune_gate, the change-card
# hook, and last teammate_rule_middleware
site = web.SockSite(runner, _dashboard_sock)
# _dashboard_sock: _reserve_dashboard_port(bind_address_for(local_only), port)
```

`reject_compressed_body_middleware` (`dashboard/slowloris.py`) answers `415`
`unsupported_content_encoding` for any request with a body and a
`Content-Encoding` other than `identity`. It pairs with the hardened runner
(`SlowlorisAppRunner`), which forces aiohttp's `auto_decompress=False` so a
compressed body is never inflated synchronously on the event loop; without the
middleware such a body would reach a handler as raw bytes.

The two internal-path sets passed to `token_auth_middleware` are the module-level
`_STRICT_INTERNAL_API_PATHS` and `_MIXED_INTERNAL_API_PATHS` that `server.py` binds
from `dashboard/server_internal_paths.py`, the
second read through `_mixed_internal_api_paths()` so an edition's mixed paths join
it — so the headless server (below) binds to the **same** sets and the two
entrypoints cannot drift.

Connected computers (feature preview `connected_computers`) adds no internal
path. No HTTP route creates or widens a sharing grant, whatever the caller
holds (a dashboard session, the internal secret, an agent IPC capability):
native consent runs on the stdio pipe between the desktop app's main process
and the `kirocrew connected-computer desktop-host` child it spawned (see
[providers](providers.md), Connected computers desktop host). The local routes
it adds only list or narrow (`GET .../local/grants`,
`DELETE .../local/grants/{grant_id}`, `POST .../local/off`), owner only.

#### `start_api_server()` — headless (`--slack-only`) parity

The `--slack-only` gateway starts `start_api_server()` instead of
`start_dashboard()`. It serves the **same** MCP tool route surface
(`_register_mcp_routes`), so it mounts an auth chain at parity
(`_install_api_middlewares`):
`make_route_latency_middleware → relay_ingress (strip only: this server builds no relay ingress) →
relay_header_strip → deny_audit_middleware → host_validation_middleware →
reject_compressed_body_middleware → csrf_middleware → token_auth_middleware(
internal_paths=_STRICT_INTERNAL_API_PATHS,
mixed_internal_paths=_mixed_internal_api_paths(), spa_shell_handler=None) →
sel_audit_middleware → slot_ownership_middleware`, then `teammate_rule_middleware` and
`_workflow_ready`. It generates and persists the same
`~/.kiro/crew/.local_secret` (or the explicit `KIROCREW_HOME`), sets
`app["local_secret"]`, and builds
`app["allowed_origins"]`. `spa_shell_handler=None` because there is no UI — a
request with no token is denied outright. Every in-repo caller (mcp-core, cron)
already sends `X-Internal-Secret`, so the change is purely additive.

The `sel_audit_middleware` **alone is not a security boundary** — it only logs.
Any minimal/alternate server that calls `_register_mcp_routes` MUST mount the
same token-auth chain; otherwise every state-changing MCP route (`/api/spawn`,
`/api/crons`, `/api/lessons`, `/api/send-message`, `/api/workflows/*`,
`/api/taskrunner`) is reachable unauthenticated on loopback (port forwarders and
browser CSRF reach `127.0.0.1`).

#### Unix-socket transport: kernel-attested `X-Session-Key` (POSIX)

TCP loopback + `X-Internal-Secret` authenticates the *installation* (any
same-uid process can read `.local_secret`), but the session identity in
`X-Session-Key` is entirely client-declared — a same-uid process could claim
any session's key. To close that gap, both server entrypoints additionally
bind a `web.UnixSite` on the **same** `AppRunner` at
`dashboard_socket_path(port)` (`~/.kiro/crew/dashboard-<port>.sock`,
port-suffixed so multi-instance homes don't collide; see `_start_unix_site` in
`server_runtime/listener.py`). The port is the BOUND one
(`_resolved_bound_port`, resolved before the site starts), never the requested
`0` of `--port auto`: clients dial the socket of the port they resolved, and the
startup unlink of a stale socket is only safe for a name whose TCP port this
process holds. A bound port that cannot be read leaves the gateway TCP-only
rather than binding `dashboard-0.sock`. Windows and any bind failure degrade to
TCP-only — today's behavior — after one log line. The socket file is unlinked
best-effort at shutdown and self-heals from stale files at startup.

For an internal/mixed-internal request arriving on that socket **and carrying
`X-Session-Key`**, `token_auth_middleware` kernel-verifies the claim before
either auth flavor can grant (see `_verify_unix_peer`):

1. `socketsec.check_peer_is_self` — anything but a positive `MATCH` (foreign
   uid, or credentials unreadable) → deny, mirroring gatewayd's
   deny-by-default register policy. On supported POSIX platforms an accepted
   `AF_UNIX` connection always yields peer credentials, so `UNVERIFIABLE`
   means the attestation mechanism itself failed.
2. `socketsec.get_peer_pid` (`SO_PEERCRED` / `LOCAL_PEERPID`) → peer pid.
3. `peer_resolve.resolve_peer_tenancy(..., signed_only=True)` (the same
   host-namespace /proc ancestry walk gatewayd uses for stub registration,
   offloaded to `internal_caller_pool.peer_identity_executor`) → the session key of the nearest
   ancestor whose `session_pid_<pid>.txt` **HMAC sidecar verifies**. The bare
   `.txt` is same-uid agent-writable and MUST NOT authorize: an unsigned
   mapping counts as unresolvable, so a planted
   `session_pid_<own_pid>.txt` cannot mint a verified identity (the sidecar
   is keyed by a subkey of the SEL trust root with the pid bound into the
   MAC). That holds against the agent's file tools, which cannot read the
   root key; the leaf is `VISIBLE` inside the sandbox, so it does not hold
   against a sandboxed shell, the residual `AGENTS.md` carries.
4. Resolved key **differs** from the declared header → **403** + SEL
   `dashboard.peer-identity-mismatch` (outcome=denied, peer pid recorded).
   One exception: a complete roster that omits the declared key while the
   ownership tables (`_bound_session_keys_on_chain`) bind that key to the
   peer's process chain. That is a `spawn_run` shared subagent, whose session
   the manager never registers, so the roster names only its parent. Such a
   declaration takes the step 5 token demand instead of the flat denial:
   without a token naming the declared key it is still refused
   `peer_session_unattested`, and a key the tables do not bind there is still
   `peer_session_mismatch`.
   Resolved and equal → proceed with `request["peer_verified"] = True`.
   Unresolvable (warm-pool runtime before claim, cron scripts, pooled MCP
   backends — no pidfile in the ancestry; or a mapping published unsigned) →
   proceed under today's semantics.
5. Peer pid hosts **several** sessions (the mapping's tenant section records a
   count above one; see the sidecar contract in `session.md`) → the resolved
   key cannot be compared, because step 3 answers per PROCESS and the question
   is which of that process's sessions is calling. Membership in the roster is
   necessary but NOT sufficient: the `.txt` is agent-readable, so a co-tenant
   could read a sibling's key out of it and declare that. Such a request
   additionally requires an `X-Session-Token` that
   `session_token_sig.verify_session_token` resolves to exactly the declared
   key — the token's MAC is keyed by the SEL trust root (refused to the file
   tools, `VISIBLE` to a sandboxed shell) and names ONE session, which peer
   credentials cannot distinguish on a shared runtime. No token, or a token naming another session → **403**
   `peer_session_unattested`, and so does a token this resolver cannot even
   name: the header arrives decoded with `surrogateescape`, so the resolver
   compares the MAC as BYTES and answers an ordinary refusal for a token whose
   text a `str` comparison cannot hold. A truncated roster does not weaken this: a
   recorded count above one is the evidence the token is required, so a
   declared key absent from a SHORT membership is still challenged rather than
   admitted as "membership unknown". Both outcomes are SEL-recorded, including
   the admitted one, and each names the roster shape it judged so the trail
   distinguishes a full membership from a short one. A verified token is
   not the last check: the declared key must also hold a live entry for the
   peer's process chain in one of the two ownership tables (lease or tenancy,
   `_bound_session_keys_on_chain`). When those tables bind any session there
   and the declared key is not among them → **403** `peer_session_unbound`,
   SEL `dashboard.peer-session-unbound`. An admitted row records
   `binding=confirmed` or `binding=no evidence`. The same check follows every
   token demand below. A 1:1 pid is unchanged and requires no token.
6. A mapping exists in the ancestry and its **MAC does not verify** → the same
   token demand as step 5, `peer_session_unattested` on failure. That includes a
   `.sig` whose text is not a hex MAC at all: the resolver compares the MAC as
   BYTES, so non-ASCII sidecar text is an ordinary mismatch here rather than an
   exception the resolver guard would turn into "unresolvable". The pair is two
   files replaced separately, so a body-changing republication is briefly visible
   as a new `.txt` beside the previous `.sig`; that reads as a mismatch for a
   body nobody forged, and it is indistinguishable from forgery. Because a
   tenancy-changing claim is exactly when the body changes, treating it as step 7
   would make the window a BYPASS rather than a degradation — a same-uid
   co-tenant can read both files, watch `.txt` move ahead of `.sig`, and drive
   its declaration into the gap to skip the demand the resolved mapping would
   have made. Attestation rather than denial, because the caller that owns the
   declared key holds a token naming it and a routine republication must not take
   its calls down. A proven RECYCLE is explicitly NOT this case: it is reported
   only after the signature verifies, so it is the publisher's attested statement
   that the pid moved on rather than ambiguity about who is calling, an agent
   cannot plant a signed one, and the orphan sweep leaves one for every live
   recycled pid — so it goes to step 7. The demand also holds when an ANCESTOR
   answers past such a mapping: the walk keeps the `unverifiable` flag, and a
   declared key that the ancestor's 1:1 mapping admits still needs a token
   naming it, because the closer pid may be a runtime of its own whose record is
   mid-republication.
7. Nothing resolved on disk, so the **live session manager** is asked which
   sessions the peer's ancestry hosts. Exactly one, equal to the declared key →
   proceed with `request["peer_verified"] = True` and no token: the manager
   itself attests the 1:1 binding. Exactly one, with a different key, or
   several → the same token demand as step 5. Disk
   absence is not evidence here: the pair lives in the data-home root, which is
   writable inside the agent sandbox, so a co-tenant reaches this arm with one
   `unlink` — and the roster it read before deleting tells it which sibling key to
   declare. Per-turn republication bounds that window without closing it, because
   the deleter picks its moment. The manager answers from memory, in this process,
   about runtimes it owns, so it is the one account of a pid's tenancy an agent
   cannot edit. Its rows are filtered to sessions (`sid` present) for the same
   reason the publisher filters them. An unreachable manager answers zero, which
   is no evidence rather than a verdict.
8. Nothing resolved and no evidence of sharing from either source — no mapping in
   the ancestry, or only a proven recycle, and a manager that knows of none or
   cannot answer → proceed under today's semantics (a warm-pool runtime before
   claim, a cron script, a pooled MCP backend outside this manager).

CSRF interplay: `check_origin`'s no-Origin branch trusts the unix transport
(`origin.request_is_unix_socket`) exactly as it trusts loopback TCP — a
browser cannot connect to the unix socket, so the cookie-attaching
cross-origin threat the CSRF check exists for cannot arrive on it. Without
this, every mutating internal call on the socket would 403 at the CSRF layer
before token auth ran.

The posture is deliberately **verify-when-resolvable / deny-on-mismatch**:
never weaker than the TCP-era check, kernel-verified whenever the gateway's
own registry can attest the peer. Strict fail-closed denial of unresolvable
peers is explicitly out of scope (it would break warm-pool and cron callers).
TCP requests never engage the branch — browser cookies, Windows, and remote
`local_only=False` deployments are untouched.

**TCP declarations are logged, not judged, except on the ledger routes.** On an internal-secret grant over
TCP loopback (not the Unix socket, not the agent socket), a non-blank
`X-Session-Key` other than `dashboard:ui` is checked with
`member_memory_auth.session_key_is_attested`. When nothing attests it, token auth
writes one `would refuse:` WARNING naming the key's kind (a closed prefix set,
else `other`), the `X-Internal-Caller` (from `KNOWN_INTERNAL_CALLERS`, else
`other`), the route template and whether a token was sent, at most once per
(kind, caller, route) every 600 s, and counts every such request in
`token_auth_callers._WOULD_REFUSE_COUNTS`. The line never carries the key, the
token, the secret or the query string.

`dashboard.unattested_session_keys` decides what happens next, and
`_note_unattested_tcp_session_key` returns whether the key was unattested so token
auth can act on it. `"log"` (the default, today's behaviour) answers the request
exactly as without the check. `"enforce"` (opt-in) refuses the unattested request
with 403 `session_required` and a `dashboard.token_auth` `denied` row; the
would-refuse WARNING still fires, so the log and the refusal name the same set. A
blank key and `dashboard:ui` stay exempt, and a check that raises returns `False`,
so an internal error never starts refusing. Flipping the default to `"enforce"` is
a later change, once the log shows which callers it would refuse
(`_note_unattested_tcp_session_key`, `unattested_session_key_mode`;
`test_token_auth_would_refuse_log.py`). This mode and
`dashboard.sessionless_internal_calls` are read by `live_dashboard_mode` through
`config.live.current`, so before the config watcher is primed at boot the on-disk
value applies, not the default; only a config that cannot be read at all yields
`"log"`.

Two route families judge the declaration per route, in either mode. Token auth
keeps the verdict on the request (`request["unattested_session_key"]`, true exactly
for the requests the would-refuse WARNING counts), and the session ledger
(`session_ledger._resolve_ledger_key`) and the work ledger
(`work_ledger_caller._refuse_unattested`, from `_caller_key` and, on the record and
report writes, before `session_control_replay.once`) refuse a marked request with
403 `session_unattested` before session recognition, writing one `denied` SEL row
(`resources="unattested_session_block"`). That is what makes their documented rule,
that a session reads and writes only its own ledger, hold for a TCP caller. The
switch is unchanged: its default, its values and what it does on every other route
(`test_ledger_routes_session_attestation.py`).

Client side, `loopback_http.loopback_urlopen` accepts a `unix_socket_path`
and `mcp_core` prefers the socket for every `_API` request when the file
exists (`_api_urlopen`), falling back to TCP **only** when nothing answered
at connect time (`FileNotFoundError` / `ConnectionRefusedError` — cases that
provably never delivered the request, so the retry cannot double-send). HTTP
error statuses and read timeouts propagate unchanged, keeping every caller's
error shape identical.

**A declaration on a shared pid passes when it carries a token**, so every
internal sender that sets `X-Session-Key` also attaches `X-Session-Token`
(`mcp_core._session_token_header`, empty when the environment holds no token).
The two agree by construction rather than by discipline: on such a pid the
identity ladder resolves the key FROM that token, so the header it declares and
the session the token attests to are the same value. The pair must not be
separated in either direction — a key without its token is refused on a shared
pid, and a token without a key would offer the gateway an identity the caller
deliberately withheld (the `unresolved:` placeholder rides in the request BODY
only). On a 1:1 pid the helper contributes no header and the request is
byte-identical to the pre-token scheme. The senders are `mcp_core`'s own
`_send` family, `mcp_tools/browser.py`'s panel command, and
`mcp_computer.py`'s tool invoke.

#### Session-less internal calls from a sandboxed process

An internal-secret call that names no session (no `X-Session-Key`, or the UI's
`dashboard:ui`) is attributed to the person: `derive_caller_app` answers `""`.
That fits the callers that run on the host (the gateway's own calls, the CLI,
the desktop app). Most Kiro Crew in-sandbox components name the session they act
for, the KAS Connection bridge on both its branches; the ones that do not yet
(some CLI commands from an agent shell) are what log mode surfaces. `token_auth_sessionless.sessionless_internal_call_verdict`
checks every call that names no session and did not arrive on an agent-socket
capability, right after the internal grant and before any other check, with
`token_auth_sessionless._caller_placement` (the owner-token mint's kind of
evidence: the connection's peer pid over the unix socket or loopback TCP, matched
against the app backends this gateway spawned or adopted, then the Linux namespaces or the
macOS sandbox state). An app backend reaches only its own app's paths
(`token_auth_app_scope._app_owns_path`: `/api/apps/<app>/`), in every mode. Any other
path, for a read as for a write, answers 403 `app_token_required`
(`app_backend_refusal`), whose message names the next step: an app token from
`POST /api/apps/<app>/token`, the credential every handler already holds to that app's
permissions. The message does not offer the secret for the app's own paths, because only
the exact paths in `server_internal_paths` read it; an installed app's own paths need the
app token as well. Each refusal writes an `internal_auth.sessionless_caller` row with outcome
`denied`. On its own paths the call is that app's: `app` is the app's name,
`is_dashboard_user` is `False`, `_enforce_app_scope` still applies, and `internal_auth`
stays, because the app's routes ask for it (`apps.local_caller_sdk`). That writes a row
with outcome `attributed_to_app`, at most one per app and path every `LOG_WINDOW_SECS`.
Routes that do not read `X-Internal-Secret` are not changed: `/api/token/local` checks
`X-Local-Secret` itself (section 2, "App backends mint through the local secret").

The peer read names every process on the caller's end of the connection
(`member_memory_auth._request_peer_pids`). Over loopback TCP it is a fresh scan for each
such request: the owner that the owner-token mint remembers for a connection is not used,
because a connection can be shared after its first request. The start id of each owner is
read between two such reads and compared after the last lookup, so the answer, an app's
name included, is about the process that called and not a later owner of its pid; an owner
missing from the second read exited or closed the connection, as a forked child does when
it runs another program, and the call is refused. A connection shared after a fork is an app's when
one owner is that app's, and on the host only when all owners are. A process is an
app's when it descends from the backend this gateway spawned or, on POSIX, when it or any
process in its chain of parents is still in that backend's OS session, which a worker
keeps when its parent, or the backend's root process itself, exits. A session counts only
while it is that backend's: its live leader has the start id recorded at the spawn, or the
leader has exited and its process group still has members, which keeps the pid from being
reused.

Descent is read over the whole chain of parents, with no depth limit
(`platform_compat_ancestry.process_ancestry`), and only while an app backend, or a
worker that outlived one, runs. The chain is read until two readings in a row agree, and
must be the same again after the sessions in it are read. A
parent that cannot be read, a loop, or a chain that keeps changing makes the caller
unidentified, and so does a backend that exits during the lookup. The processes above a
host command belong to other users too (`sshd`, `login`, a service manager), so each
platform is read through an interface that answers for those: `/proc/<pid>/status` on
Linux, `PROC_PIDT_SHORTBSDINFO` on macOS, one `NtQuerySystemInformation` snapshot on
Windows. A Windows process whose parent exited ends its chain, and so does one whose
recorded parent was created after it, because the pid was reused.

Two callers of an app backend are not matched, and are then attributed as they were
before this check existed:

- A worker detached from its backend: neither its whole chain of parents nor the session
  of any process in that chain leads to a backend. On POSIX the backend's session stops
  counting once the root exited and left its process group empty. On Windows the worker
  broke away from the Job below, or its backend was given none, and then lost a parent.
- On a Linux host whose `/proc` is mounted with `hidepid=`, a worker below a process that
  runs as another user, or below a hidden one whose session leader does. The chain ends at
  such a process, because refusing there would refuse every command under `sshd`.

`hidepid=` hides a process in two cases, and each needs positive evidence to end the chain.
Another user's process is one for which `kill(pid, 0)` answers `EPERM`. `sshd`'s own
process for a login runs as the user and is hidden too: `kill(pid, 0)` succeeds, and the
leader of its session (`getsid`) answers `EPERM`. A hidden process whose session leader is
this user's, has exited or cannot be read leaves the caller unidentified. There is no
further exception for other ways to log in: a host command below another hidden process is
refused while an app backend runs. The user service manager is one from systemd 254 on,
because `pam_systemd` gives it `CAP_WAKE_ALARM`. Mounting `/proc` with
`hidepid=2,gid=<group>`, for a group the gateway's user is in, makes the chain readable
again (`src/kiro_crew/docs/security-model.md`).

On Windows the Job object that the backend's cleanup tree keeps takes the session's place
(`platform_compat.windows_tree_job_member_pids`): a process in it is the app's, also after
its parent or the root exits, until the tree retires and ends its members. The record holds
the root's `Popen`, so the root's pid cannot be reused while the record exists. A worker
that broke away from the Job, or whose backend was given no Job (cleanup capacity refused,
or the assignment failed), is matched by descent alone.
A backend this gateway adopted rather than spawned is matched by the owners recorded at
adoption (`apps.backend.adopted_backend_apps`): a process is the app's when it, or a
process in its chain of parents below the gateway, is such an owner still running with the
recorded start identity, or, on POSIX, when the process or one of those parents is in an
OS session that owner leads. A stop or health rebind keeps displaced owners on record
until their exit or PID reuse is confirmed. An unreadable identity does not match or
remove the record. A connection attributed to more than one app is refused, including
when the apps adopted the same process or matched through different parents or session
leaders. If the parent chain changes or a lookup fails after an owner matches, both
named and session-less calls are refused because another owner cannot be ruled out.
With no match, the lookup still raises the read error. A worker detached from an adopted
backend with no such parent or session is not matched.

A call that names a session is looked up too, because a backend can declare any session
(`token_auth_sessionless._named_session_app`). The lookup runs only while
`apps.backend.backends_may_be_running` answers `True`; with no app backend it costs
nothing. Only a positive match changes the answer: such a call gets the rule above (its own
app's paths only, as that app, whatever session it declares, and the declared session
supplies no app claim). Every other call, one whose process cannot be read included, keeps
its answer and writes no row from this check. So a named call is still the person's when the
backend cannot be matched: the two cases above, a lookup that fails, and a backend that
closes its connection or exits before the gateway reads its owners. Over loopback TCP the
lookup runs on `internal_caller_executor`; on Linux it first lists the processes under the
backends (`apps.backend.backend_process_candidates`) and reads only their descriptors. That
listing opens files of the backends' own processes only
(`platform_compat_ancestry.child_map_below`); when these cannot be read steadily it is one
pass over every `/proc/<pid>/stat`. Calls that wait together share one such list
(`dashboard/app_backend_pass.py`), read by a pass that began after they came in, as a list
of a call's own would be. The list only bounds whose descriptors are read: each call's
owners are read for that call alone, and an empty list means no backend.
A connection the gateway itself holds is its own call. A caller no process
can be named for (no readable owner, owners in two apps, any owner that exited before it
was matched, or no match while a backend's Job or the caller's chain of parents could not
be read) is refused with 403
`session_required` and a `denied` row in every mode and on every platform, because
nothing shows that it is not an app backend. A unix socket names the pid that connected,
also after that process has exited, so a caller is named only while it is still that
process (`member_memory_auth._unix_peer_unchanged`), for this check, the external-terminal
grant and the owner-token mint alike. The external-terminal grant is redeemed only with the
internal secret, over loopback TCP or the dashboard's own socket; the agent socket, which
admits a call on a capability, is refused there. On Linux 6.5 and later the kernel binds
`SO_PEERPIDFD` to the process that connected, and that pidfd must show it running. On an
older kernel and on macOS the gateway notes the peer's pid and start id once, when it
accepts the connection (`slowloris.SlowlorisRequestHandler.unix_peer`, kept with the
connection), and both must be unchanged. One limit remains there, and is on `main` too: a
process that connects, exits before the gateway accepts the connection, and whose pid
another process has by then, is read as that process. `enforce` also refuses, over the
socket, an app backend that the owner-token mint's check does not admit, such as a sandboxed
one that is still starting or being stopped. Apart from the exited owner and the unread
Job or chain, the callers this refuses are ones the owner-token mint refuses too: a process of another user, and a CLI that reaches a
containerized gateway through a mounted socket. Over TCP it also refuses a process of the
gateway's own user that holds a capability the gateway lacks, because Linux then hides its
descriptors. `pam_systemd` 254 and later gives `CAP_WAKE_ALARM` to a login on the
computer's own screen, so a program started there outside the user service manager has it,
while a gateway started over `ssh` or as a service does not. Kiro Crew's own callers that
name no session therefore use the gateway's unix socket when there is one
(`loopback_http.gateway_socket_kwargs`, `website/electron/gateway-socket.js`), where the
kernel names the caller. They use TCP when that path holds no socket
(`loopback_http.is_socket_file`) or nothing listens on it; the check is the same on both
transports, so the change of transport admits no app backend. A call
the check does not place on the host and that is not an app backend is decided by
the mode below. Windows has no OS sandbox: an identified process there is an app
backend or on the host. The blocking peer read runs on
`internal_caller_pool.internal_caller_executor` (`mc-callercheck`), as does the same check in
`sandboxed_internal_caller`, never on the owner-token mint's
`local_auth_executor` (a unix socket's session-less or named-session lookup is cheap and
runs on `peer_identity_executor`, so it never waits behind a TCP scan): over loopback TCP the read walks every process's
descriptors, and one call per internal request must not queue the mint.
The Unix-socket peer checks in `token_auth_callers` (the tenancy walk and the
per-session token check) run on the same module's `peer_identity_executor`
(`mc-peerid`), never on `subprocess_executor`, whose spawns and teardowns can hold
every worker for minutes on a busy host.

`dashboard.sessionless_internal_calls` decides the outcome. The check runs on
every such call in both modes, including repeated caller and path pairs and a
burst: a call waits for its own verdict, because admitting it unchecked would take
an app backend for the person. `"log"`, the default, admits a call not placed on
the host; a pair not placed on the host writes at most one `would_deny` row every
`LOG_WINDOW_SECS` (600 s). The caller in the row and its counter/timestamp
bucket is `X-Internal-Caller` only when it belongs to `KNOWN_INTERNAL_CALLERS`;
every other value, including a missing header, becomes `other`. `"enforce"` looks
at every such call, refuses one not placed on the host with 403
`session_required`, and writes a `denied` row each time. A host caller the kernel
identifies but cannot place (a gateway service with a private mount namespace) is
counted as sandboxed, the same limit the owner-token mint has. The setting is read from the live config on each
call, and the Settings Advanced page shows it read-only. This is step 2 of the
staged plan in #42971, inside
[rfc-sandbox-ipc-capability.md](../../request-for-change/rfc-sandbox-ipc-capability.md)
goal 1; the default moves to `"enforce"` in a later change once the log shows no
Kiro Crew caller of this shape.

Whatever that mode says, the chat routes that act as the person already hold such
a caller to an agent's reach (`dashboard/sandboxed_internal_caller.py`). The rule
covers an internal-secret call with no app claim that the same host check does not
place on the host, whether it names a session or not, and is skipped on Windows:

- `POST /api/chat` is never a person's send from it. With an attested session
  (`member_request_scope` verified) it runs as an agent-origin send: the
  agent-origin redaction, no human-turn mark, the `crew` actor. With none it is
  refused 403 `session_required`. An attested `cron:` caller keeps its own
  `cron_creator` path and is not judged here. The body's `slot`, when an open slot
  has that name, must be its own (`effective_session_key`), one it opened
  (`_sandboxed_opener`, held on the slot in memory), or one `session_send` would let it reach: `chat_target_refusal`
  runs `authorize_target(..., operation="send")` and answers its refusal 403 with
  its code. A name no open slot has opens a new chat, as before.
- `POST /v1/chat/completions` holds it the same way (`openai_compat.api_completions`):
  with an attested session the turn runs with `_directive_user_origin=False` and
  the `crew` actor; with none it is refused 403 `session_required` in the route's
  OpenAI error shape, before any slot is created. The crew container front
  posts here with `X-Internal-Secret` and no app token from the host. It clears its
  dumpable flag, so the gateway cannot place it on the host: this route refuses it, and
  over loopback TCP the session-less check above refuses it first, with the same status
  and code (#57214).
- On both routes the stored request row names the `crew` actor (`turnActor`) and
  never carries `personRequest`, and `chat_regenerate` withholds user origin from a
  row whose actor is not the person unless the person's own mark is on it (an edit
  of that queued card), so a Regenerate the person presses on that answer keeps the
  first run's limits. A row whose marks name no sender is covered by its first run
  instead: a turn that runs without the person's authority (an app's one-message
  request, a peer session's send, an App SDK send, a queued card a restart hands
  back), or narrowed as a linked channel's turn whoever typed it (a Slack thread,
  a channel hand-off's queued reply), marks its row `personAuthorityWithheld`
  (`turn_entry`), and the Regenerate withholds user origin from a row with that
  mark, so it never runs as the person's own turn. A channel's text also marks
  its row `channelOrigin`, and the Regenerate runs that row with channel origin,
  so every check a channel turn meets (YOLO's reach, the guide's channel refusal,
  a code channel's sender check) holds on it too. A steer opens no turn, so
  `steer_into_running_turn` marks its own row: a peer's or a channel's steer
  carries `personAuthorityWithheld`, and a channel's `channelOrigin`. Both marks
  are only ever written as `true`, so a hand-edited one can only take authority
  away. A row written before the marks existed is read from its other marks
  alone for the person's authority, and regenerates without channel origin. A
  Regenerate, and a recovery attempt that took over its target, is never allowed
  to end quietly with `nothing_to_do`, whoever sent the row: the person pressed
  it to get a new answer.
- On the routes in `OWN_SLOT_ROUTES` (`POST …/project`, `…/workspace`, `…/agent`,
  `…/fork`, `…/stop`, `…/interrupt`, `…/side/stop`, `…/slack-link`, `…/mirror-link`
  and `DELETE /api/chat/slots/{slot}`), the per-slot checkpoint admits it
  only when its attested key equals `effective_session_key(slot)`, or when an
  attested `cron:` key equals the slot's `_created_by` (the slots that script cron
  opened, the same fence `cron_creator_admission` applies on its other routes). A
  cron's fork of a slot it opened carries the cron as the child's `_created_by`,
  so the cron keeps reaching the child, and is a cron-origin slot that is not
  counted as a person's session, as `slot_create` makes one. A cron admitted on
  `_created_by` is also held to that creator at the point of use, so a slot
  replaced under the same key while the request awaits is refused. A caller naming
  no attested session gets 403 `session_required`; any other slot, a missing one
  included, gets 403 `owner_only`. Both write an
  `internal_auth.sandboxed_chat_caller` `denied` row. An admitted caller is held
  to the slot's `effective_session_key` at the point of use too
  (`rebound_refusal`): the project, workspace
  and agent handlers check the session they act on through `_app_cancel_denied`
  under their lock, the fork handler through `fork_slot`'s synchronous `recheck`,
  and the close through `close_slot`'s `pre_pop_check`, so a slot rebound to
  another session while the handler awaits is refused 403 `owner_only`. Stop and
  interrupt check the session of the turn they cancel (`_cancel_target`) the same
  way, so a turn that started before its slot was rebound is the owner's to stop.
  The side stop is held at the checkpoint only: its handler makes no
  point-of-use check, for the session or for a cron's creator.
  To stop a session it manages, an agent uses `session_stop`, which has its own
  fence.
- The routes in `PERSON_ONLY_ROUTES` (`…/regenerate`, `…/edit-resend`,
  `…/rewind`, `…/continue`, `…/repair-images`, `…/side/turn`,
  `POST /api/chat/threads/{mid}/reply`, and `PATCH`/`DELETE` on
  `…/queue/{queue_id}` and `…/side/queue/{queue_id}`) put words into a chat as the
  person, or change the person's queued words, and have no agent-origin form, so the
  checkpoint refuses such a caller on any slot: 403 `session_required` with no
  attested session, else 403 `owner_only`. The one exception is an attested `cron:`
  script on a slot whose `_created_by` is its own key, which reaches them as on main.
- The cron run, cancel, ack, to-chat, history and history-detail routes
  (`handlers/cron_runs.py`) and every Task Runner route that names one run (cancel,
  pause, delete, rename, step edit, retry, plan context, plan YAML, to-chat, plan
  edit, execute, and from-chat on an existing plan) hold it to its own object
  through `own_target_refusal`: the attested key must be the job's `session_key` or
  its `cron:<id>`, or the run's registered origin, `cron:` keys compared by job id
  (`cron_owner_matches`), the job read strictly (a store that cannot confirm the
  owner answers 409). A missing job is refused, except on run and cancel, whose own
  404 answers. The unified cron history and the Task Runner status list only its
  own jobs and runs (the status's top-level `agent` too), and the
  refine status, cancel and answer routes, and a refine start while another runs,
  are held to the session that started the refine. 403 `session_required` with no
  attested session, else 403 `owner_only`, with the same `denied` row.

Two body fields that name a session are held to the request's own key for every
internal caller, sandboxed or not:

- `POST /api/send-message` keeps `caller_session` only when it names the caller:
  the attested `X-Session-Key`, else the bare header, `cron:` keys compared by job
  id. Any other value is dropped (the send goes to the notification) with a
  `send_message` `denied` row, `caller_session_not_caller`; nothing is refused.
- `POST /api/browser/op`, `/api/browser/handback` and `/api/browser/ask/poll`
  refuse 403 `session_key_mismatch` a body `session_key` that differs from the
  header, or one with no header unless it is the tool's `anonymous:<pid>`
  (`session_key_match`, the rule the computer-use invoke route uses).

Windows has no OS sandbox to tell such a caller apart, so this rule does not apply
there.

The owner's browser, `kirocrew chat --headless` (an owner cookie), host callers and
app callers are untouched. The approval and mode routes refuse every internal
caller but a `cron:` key on `chat_mode` (`deny_session_approval_caller`), as before.

### 6. `gateway.py` Integration

`_init_dashboard()` (in `slack/gateway_runtime/service_boot.py`) resolves config and passes to `start_dashboard()` (abbreviated):

```python
configured_host, dashboard_port = parse_dashboard_url(self._cfg.dashboard.url)
self._local_only = is_local_only(configured_host, self._slack_enabled)
await start_dashboard(
    ...,
    slack_connected=self._slack_enabled,
    local_only=self._local_only,
    configured_host=configured_host,
)
```

`_init_api_server()` (the `--slack-only` / `--no-dashboard` path) resolves the
same `configured_host`/`local_only` and forwards them to `start_api_server()`,
so the headless server's CSRF origin allowlist and Host allowlist match the
dashboard's:

```python
configured_host, dashboard_port = parse_dashboard_url(self._cfg.dashboard.url)
self._local_only = is_local_only(configured_host, self._slack_enabled)
await start_api_server(
    ...,
    local_only=self._local_only,
    configured_host=configured_host,
)
```

## Relay-delivered requests

The Kiro relay terminates a person's connection, verifies their Kiro access token,
removes it, and names the verified person in its own protocol message on the
Crew's host connection. The Crew's relay client, in process, turns each relayed
request into an HTTP request to this gateway's loopback TCP listener and stamps the
person as `x-kiro-relay-user`. `dashboard/kiro_relay/` is the Crew's half of that
contract, and `relay_client/` is the relay client that calls it. All of it is behind
`tunnel.relay_enabled`, **off unless it asks for the relay**
(`remote_control/hosting.py`: `true`, or unset on a Crew with a team key or a
workload identity, a personal sign-in included): off, the gateway builds its
`RelayIngress` off and starts no relay client. An LTS build ignores that
local switch with the rest of the `tunnel` control
([platform-context § Local switches with no governance key](platform-context.md#local-switches-with-no-governance-key-edition_lockspy)).

**The relay-path header rule.** Crew trusts `x-kiro-relay-user` only on a request
its own relay client handed over, never on a local, tailnet, tunnel or any other
request; on those, the client-sent strip drops every `x-kiro-relay-*` header.
`relay_ingress_middleware` is the outer of the two relay-header layers in both
chains (only route latency is outer to it), with the client-sent strip
(`relay_headers.relay_header_strip_middleware`) just inside it. On a request that
carries any relay header:

| The request | What happens |
|---|---|
| no handover credential, or the relay is off, or the headless API server | handed on unchanged; the client-sent strip just inside drops every relay header (one warning, no values logged), refuses with 400 a request whose headers it can't rebuild without one, and the request is served as what it is |
| a handover credential that does not match | `403 relay_handover_invalid` |
| a matching credential, but not on loopback TCP (the Unix socket, a widened bind) | `403 relay_handover_transport` |
| no host connection bound | `403 relay_not_connected` |
| zero, two or a malformed `x-kiro-relay-user` | `403 relay_user_invalid` |
| a personal Crew, and the named user is not its owner | `403 relay_not_owner` |
| a remote limit applies (below) | `403` with that limit's code |
| a verified handover whose headers can't be rebuilt without the relay header (a value that can't be re-encoded) | `400 relay_header_invalid`, never served with the header |
| a `GET` or `HEAD` of the bare `/`, with no query and no `Upgrade` | `302` to `/chat`: the relay root is the Crew address the control plane hands out, and the dashboard's home is `/chat`. Every other path, a query on `/`, and a direct (non-relay) `/` are served as before |
| otherwise | served as relayed |

**The strip inside the rule.** Both layers name relay headers by one definition,
`relay_headers.RELAY_HEADER_PREFIX`, which `kiro_relay.caller` imports for the
headers the relay client stamps and `kiro_relay.ingress` reads through
`relay_headers.without_relay_headers`. The rule drops nothing on a request it does
not serve: the strip is the one place a client-sent relay header is dropped
(`test_a_request_without_a_handover_goes_on_unchanged_to_the_strip`). A verified
handover the rule serves carries no relay header, so the strip just inside it
passes the same request object through and cannot remove or override the identity
the rule set. A clone there would matter: aiohttp resets `request.remote` to the
socket's peer on a clone, which would turn a relayed request back into a loopback
one. So the order (`test_dashboard_server_composition_contract_reach.py`) and the
empty hand-on (`test_the_strip_inside_the_ingress_keeps_a_verified_handovers_identity`)
are both pinned.

**The handover seam.** `RelayIngress` (one per dashboard app, at
`app["kiro_relay_ingress"]`) is what the relay client calls: `bind_host` with a
`HostBinding` once its host connection is up (the Crew's kind and, for a personal
Crew, its owner's Kiro user ID), `stamp_headers` for every request it hands over,
and `unbind_host` when the connection ends. `stamp_headers` drops every relay
header the person's client sent, then adds `x-kiro-relay-user` from the relay's
message and the handover credential. The credential is random, held only in this
process's memory (never on disk, in the environment or a log) and rotated on every
`unbind_host`, so no other process can mark a request as the relay's and a stamp
from an earlier connection is refused. An ingress built off refuses `bind_host`
and `stamp_headers`.

**A host connection whose hand-offs keep failing.** A failed hand-off ends only its
own stream, so on its own a Crew whose loopback listener is gone would stay
connected, keep renewing its host token and answer every request with
`crew_unreachable`. Each host connection therefore counts consecutive hand-offs
that failed on this side (`relay_client/handoff_watch.py`): the listener refused,
reset or timed out the connection, or the hand-off was unbound. A refused access
token is not counted, and any hand-off the web server answers, a refused WebSocket
upgrade included, resets the count. At 10 the client checks the listener once
(`LoopbackIngress.probe`: the hand-off is bound and a plain TCP connect succeeds
within 3 seconds), at most once per 30 seconds on one connection. A failed check
logs one warning with its reason and closes the connection with 1000, so the
client's usual reconnect registers the Crew again and binds the hand-off afresh;
a passing check logs once and resets the count
(`test_relay_client_handoff_watch.py`).

**Who a relayed request is.** A relayed request is a clone with every relay header
removed, `request.remote` set to `kiro-relay` (not an address, so no
loopback-trusting check reads it as local: the internal-secret branch, the no-Origin
CSRF branch, `is_direct_local_request`), and a `RelayCaller` at
`request["kiro_relay_caller"]` carrying provenance `kiro_relay` and transport
`remote`. `is_proxied_request` answers true for it. Each sign-in provider is a
separate Kiro user, so a personal Crew honors only the same provider and the same
user as its computer: the owner match is exact on the stable ID, never an email or
display name. A team Crew makes the stamped person a teammate.

**The access token check.** The stamped ID is checked by the relay client, not
taken on trust from the relay, whenever the relay's `request` or `ws-upgrade`
frame carries the person's Kiro access token (`accessToken`, optional until the
relay sends it on every frame; a non-string one is a malformed frame).
`relay_client/access_token.py` verifies it before the caller is stamped: ES256
under a key from the issuer's key set (`<iss>/.well-known/jwks.json`, cached,
fetched again only for a key ID it does not hold and at most once per 10 seconds),
`typ` `kiro-relay-access+jwt`, `aud` `kiro-relay/access`, `iss`, `rgn`, `ep` and
`kind` equal to what the Crew's own host token names (the lease service hands
the host token over, and the same issuer mints both), `nbf` and `exp` with 30
seconds of skew, a lifetime of at most 300 seconds, and `sub` equal to the
frame's `user`. The stamp then names the verified `sub`. A token that fails any
check is never stamped: the HTTP request ends with a `crew_unreachable` error
frame naming the refusal, a WebSocket with a refused close, and the refusal is a
rate-limited `relay_access_check=refused reason=<code>` warning plus a denied SEL
row (`relay_token_<code>`). A token whose key ID the Crew does not hold is
refused `key_set_unreachable` when the last fetch of the key set failed (no
answer, a timeout, a non-200 answer or a document that does not parse), and
`unknown_key` when that fetch succeeded without the key ID; which tokens are
refused, the 10-second refetch bound and the keys kept after a failed fetch are
the same either way. So a Crew whose egress, DNS or TLS to the issuer is broken
says so rather than reading like a bad token: the `key_set_unreachable` warning
adds `key_set=<url> error=<exception class>`, the fetch failure is its own
`relay issuer key set fetch failed: <url> (<exception class>)` warning, and the
relay provider's `status_snapshot()` carries `access_check`
(`{key_set_url, key_set_error, key_set_error_at, key_set_ever_fetched}`) while
the host is bound and the last fetch failed, and drops it on the next fetch that
succeeds. `access_check` is left out of `state` and `error`, which keep
describing the host connection. `TunnelManager` projects it onto
`TunnelStatus.access_check`, `/api/tunnel/status` adds it as `access_check` only
while it is set, and `kirocrew doctor` reads that route as the owner and prints a
`relay keys:` row naming the URL and the host to allow, counted as an issue
(`test_tunnel_manager.py`, `test_cli_doctor_gateway_row.py`). No response body or
token is recorded. A frame with no token is handed over as the relay
named it, counted in `LoopbackIngress.tokenless_frames` and logged as one
`relay_access_check=absent` warning per 10 minutes; requiring the token waits for
the relay to send it. The token is never logged or part of a `repr`
(`test_relay_client_access_token.py`).

**The person's email and name.** When the relay's `request` or `ws-upgrade` frame
carries `userEmail` or `userName`, the relay client checks each against the
contract's grammar (`relay_client.protocol.is_display_email` and
`is_display_name`) and drops a bad one without refusing the frame. `stamp_headers`
then sets `x-kiro-relay-user-email` (ASCII, as sent) and `x-kiro-relay-user-name`
(RFC 8187, always `UTF-8''` followed by attr-chars and `%HH`) only for a non-empty,
valid value. The ingress decodes them once, on a verified handover only, into
`RelayCaller.email` and `RelayCaller.display_name`; a repeated, malformed or
over-long value is ignored and the request is still served. Both are display only:
they are not part of `RelayCaller` equality or repr, never decide the owner check,
admission or a remote limit, and are never logged or counted. They share the relay
prefix, so a client-sent copy on any other request is dropped by the strip.

**Token auth.** The relay is the authentication, so `token_auth_middleware` admits
the published caller before any other branch: the owner of a personal Crew as the
owner's own subject (`owner_id`, or `local-app` when none is configured), so every
owner gate decides for them as for the owner at the machine; a teammate as
`relay:<Kiro user ID>`, which is never the owner's subject: the owner gate admits
them as a Shared Crew teammate on every route no owner-only rule keeps
([shared-crew § What a teammate may do](shared-crew.md#what-a-teammate-may-do)). It publishes `user`, an empty
`app`, `is_dashboard_user`, `auth_from_query_token=false` and an empty
`auth_token`. Admission runs before every token branch and token auth returns
right after it, so no Crew credential is read, honored or issued over the relay: a
`?token=` or session cookie a relayed request carries is never validated, pinned,
exchanged or turned into an app scope, and no Crew cookie is set on the response.

**Remote limits** (`kiro_relay/limits.py`), applied by the ingress after the owner
check, to the owner and teammates alike (what a teammate may do inside the Crew is
the owner gates' question, not the transport's):

| Limit | Code | Routes |
|---|---|---|
| Local-only | `relay_local_only` | the strict internal API paths, and any request presenting `X-Internal-Secret`, `X-Local-Secret` or `X-App-Secret` |
| Instances | `instances_disabled` | `/api/instances` and everything under it, for everyone remote. The code the instances gate already answers when the feature is off, which the dashboard reads as "no instances here" |
| Local token and secret routes | `relay_local_credential` | `/api/token/local`, `/api/auth/mobile-link`, `/api/tailnet/mobile/qr`, `/api/auth/refresh`, `/api/apps/<name>/token`, `/api/apps/register`, each path a shipped built-in app declares as a `relay_credential_paths` host grant, or a former built-in's pin row froze from its deleted copy (`apps.builtin_host_grants.is_relay_credential_path`, read on each request, never at import; today Dev Fleet's `/api/apps/dev-fleet/pod-token` and `/apps/dev-fleet/api/pod/token`, a pod's dashboard token), and while the frozen read raises, every path a frozen row could name: below the root of `/api/apps/<app>/` or `/apps/<app>/` for an `<app>` a pin row may carry (`manifest_names.app_name_error`, so never a shared `/api/apps/<segment>` route) that this build ships no copy of ([App Kit §34](app-kit-platform.md#34-what-a-built-in-asks-of-the-host-is-the-built-ins-own-data)), `/api/webhooks/tokens` and `/v1/crew/inbound-webhooks`, each with what is under it (a webhook bearer and signing secret that invoke an agent on their own), `/api/logout`, `/api/logout/link`, `/api/update/revalidate`, `/api/secrets` and under it, `/api/security/redacted-value` (the owner reveal of a redacted credential), the routes that write a credential: `/api/auth/mobile-link/status` (its body is the link), `/api/connections/mint`, `/api/connections/premint`, `/api/mcp/client-secret`, `/api/mcp/client-secret/clear`, `/api/crons/<id>/secrets`, `/api/kas-login/api-key` (not `/api/kas-login/api-key/remove`, which stores nothing), `/api/shared-crew/tailscale/credential`, `/api/shared-crew/tailscale/invites`, `/api/shared-crew/tailscale/invites/<id>` and its `/resend` (the agent config and file-download reads `instance_pane_route_class` also classes are not in this row), `/api/relay-viewer` and under it (the relay viewer calls the control plane with this machine's Kiro sign-in and mints relay access tokens) |
| Shutdown | `relay_shutdown_refused` | `/api/shutdown` |
| Non-canonical path | `relay_path_noncanonical` | a path with a `%` left after decoding, an empty segment or a dot segment, checked before any route: a later hop could read it as another path (the app proxy re-encodes what it captured, so `%2574` reaches an app's backend as `t`) |

**App proxy.** A relayed owner of a personal Crew reads as `owner-session`
([App Kit §24](app-kit-platform.md#24-a-backends-principal-claim-is-opt-in-and-bound-to-one-request)),
and so does a teammate, who passes the owner predicate: the claim names the
teammate's own `relay:` subject, never the owner's.

**Audit.** Ingress refusals are `relay_ingress` rows (source `kiro_relay`, the code
as the error). Token auth's rows and the request audit name the person,
`relay:<Kiro user ID>`, with the `_via_proxy` suffix and `forwarded=true`.

Tests: `test/test_kiro_relay_caller_identity.py`, `test/test_shared_crew_teammate_owner_access.py`, `test/test_relay_frozen_host_grants_closed.py`.

## Configuration

Single `dashboard.url` field on `KiroCrewConfig` (default: `""`), loaded from `config.json → dashboard.url`.

```json
{
  "dashboard": {
    "url": "http://my-host.example.com:8080"
  }
}
```

`is_local_only()` determines the bind address and CSRF origins (not token auth).
In the public build it always answers local-only, so the gateway binds
`127.0.0.1` whatever `dashboard.url` names; it answers otherwise only behind a
managed proxy, and there is none in OSS. To reach the dashboard from elsewhere,
run your own reverse proxy and add its origin through `dashboard.url` or
`KIROCREW_CORS_ORIGINS`. `KIROCREW_BIND` (env) overrides only the bind address
(`bind_address_for`): the container image sets `0.0.0.0` so a published port is
reachable, and URLs, CSRF origins and host canonicalization still follow
local-only.

Note: Loopback is accepted by `origin.check_origin()`'s no-Origin CSRF branch, supporting local POST clients. Ordinary loopback requests remain token-gated (`token_auth.token_auth_middleware()`; `test_loopback_requires_token`); internal routes use their separate secret or mixed cookie-authentication branches.

`KIROCREW_PORT` env var overrides the port (dev mode).

`KIROCREW_TRUSTED_FRONT_MODE`, `KIROCREW_TRUSTED_FRONT_PORT` and
`KIROCREW_TRUSTED_FRONT_BIND` open the trusted-front port
([Trusted-front port](#trusted-front-port-a-front-that-authenticates-the-person-itself)).

## Cookies

### Access cookie
- Name: `mc_token_{port}` (e.g. `mc_token_5476`)
- Value: the full access token string
- Attributes: `HttpOnly`, `SameSite=Lax`, `Path=/`
- `Secure`: set when `is_https_request(request)` is true — i.e. `request.scheme == "https"` **OR** an `X-Forwarded-Proto: https` header from a **loopback** peer (a TLS-terminating tunnel/reverse proxy that forwards plain HTTP to the loopback-bound gateway). Restricting the header to a loopback peer means a remote attacker can't forge it. Localhost plain HTTP must NOT set `Secure` or the browser refuses to send the cookie back (and the `wss://` dashboard WebSocket would flap online/offline)
- `max_age`: remaining seconds from `session_exp`, bounded by the access-session limit enforced by `token_auth_middleware()`.

### Refresh cookie
- Name: `mc_refresh_{port}` (e.g. `mc_refresh_5476`)
- Value: the refresh token string
- Attributes: `HttpOnly`, `SameSite=Lax`, `Path=/api/auth` (sent to both `/api/auth/refresh` and `/api/auth/logout`)
- Behind a prefix-stripping reverse proxy (the dashboard built with `KIROCREW_BASE_PATH=/kirocrew`, the proxy stripping `/kirocrew`), the path is `<prefix>/api/auth`, where the prefix is the path of `dashboard.url` (`urls.dashboard_path_prefix`), the public URL the operator sets. No path, `/`, an invalid URL, or a path with an empty, `.`/`..` or non-unreserved segment keeps `/api/auth`. A prefix at or under `/api/auth` keeps `/api/auth` too (`refresh_cookie_path`): the browser already sends a cookie at that path to the prefix's refresh and logout routes, so the cookie has one path. Every writer and clearer takes the path from `refresh_tokens.refresh_cookie_path`: the `?token=` exchange's mint and its `no_refresh` clear, `/api/auth/refresh`, `/api/auth/logout`, and the other-port cookie cleanup (`refresh_tokens.foreign_port_cookies`) at both of its call sites. The path always ends in `/api/auth`, never `/`. The API-only server does not hold `dashboard.url` and keeps `/api/auth`
- `Secure`: conditional on `is_https_request(request)`, same rule as the access cookie
- `max_age`: remaining seconds from the refresh `session_exp`, bounded by refresh-token validation (`test_tr_u_04_session_exp_within_max`).

### Cookies shared across ports

Opening a valid renewable `?token=` link sets both sign-in cookies on the HTML
GET response. Sign-in and rotation expire each visible foreign cookie whose
`session_exp` has passed, even when the cookie jar is small.

Above 6 KiB of visible per-port Crew auth cookies, idle ports go oldest first,
ordered by each port's newest token. Ports issued within `MAX_SESSION_TTL_SECS`
keep their remaining cookies under both size limits. Other apps' cookies count
toward the 8190-byte projected Cookie header limit. This limit triggers eviction
only when removing idle ports can bring the header within budget.

The projection uses the incoming wire length and the cookies the response will
replace. On a page outside the refresh cookie's path, each visible foreign
access cookie supplies a size estimate for its hidden partner. Evicting the port
expires the access cookie at `/` and the refresh cookie at the configured refresh
path. A sibling with only a hidden refresh cookie contributes no estimate.

## Error Handling

| Scenario | HTTP Status | Response Format |
|----------|-------------|-----------------|
| No token (query or cookie) | 403 | JSON for `/api/*`, HTML for pages |
| Expired token (link window or session) | 403 | JSON for `/api/*`, HTML for pages |
| Invalid HMAC signature | 403 | JSON for `/api/*`, HTML for pages |
| IP mismatch | 403 | JSON for `/api/*`, HTML + SEL log |
| Link re-presented inside its link click window | 200 | Allowed by design — re-exchanges for a fresh session cookie bound to the presenting peer (`test_link_token_still_reusable_via_query_param_after_exchange`; see *Link re-exchange is deliberately allowed*) |
| Link string presented as the `mc_token_{port}` cookie | 403 | Rejected: it carries no `kind=session` (`link token is not a session`); once exchanged, its nonce is also on the persisted denylist |
| Consumed token from different client | 403 | JSON for `/api/*`, HTML for pages |
| Malformed token (can't decode) | 403 | JSON for `/api/*`, HTML for pages |
| Invalid duration in `!dashboard` | N/A | Slack usage message |
| `POST /api/auth/refresh` whose rotation, or whose reuse revocation, could not be persisted | 503 | JSON `code: refresh_state_unavailable`; the refresh store is then degraded and fails every refresh closed until its storage is repaired and the gateway restarted |
| `POST /api/auth/logout` whose revocation could not be persisted | 503 | JSON `logged_out: false`, `code: refresh_state_unavailable`; the cookies are still cleared |

HTML 403 page directs users to create a mobile sign-in link from an existing
dashboard session; if no other device is signed in, it restores the
`kirocrew token` CLI recovery path. The middleware never raises unhandled exceptions.
That page names `kirocrew token` on every install: it is served before
authentication, so it does not say which kind of install answers.

The dashboard client reads a refusal by its shape. A response carrying
`X-Auth-Required: true` is this middleware's own denial. It is a 403 everywhere
except `/v1/*`: JSON with `error` and `code` on `/api/*`, an HTML page
elsewhere, the frozen `POST /v1/chat/completions` included. On every other `/v1/*`
path, one with no route yet included, it is the Crew API error
body `{"error": {"type", "code", "message", "param", "request_id"}}` with
`X-Request-Id`: a 401 `authentication_error` whose `code` defaults to
`invalid_token`, carrying `WWW-Authenticate: Bearer error="invalid_token"`, except
an app token refused on `/v1/crew/owner/*`, which is a 403 `owner_only`. On either status `website/src/api/client.ts` tries one silent refresh and
raises the re-auth banner only when that refresh is terminal; an embedded pane
tries the same refresh and, when it fails, hands recovery to its hub instead of
raising the banner. In the desktop app's main window on the gateway it runs,
`website/src/api/desktopSignIn.ts` first asks the app once per lapse, through
`window.desktopSignInAPI.signInAgain()`, to mint a token with its local-secret
mint and exchange it on `GET /api/auth/me?token=` in the window's own session
(`website/electron/sign-in-again.js`, behind the shell's local-dashboard gate);
the page gets back only `{ tokenAccepted, ownerOk }`, never the token. The banner
shows only if that answer is not `tokenAccepted`. The try is spent until a request
proves auth works again (the `removeAuthBanner` 2xx path) or the person dismisses
the banner, so an exchange that is accepted without restoring requests, or a
refused one, reaches the banner on the next 403 instead of asking again. A
terminal refresh answering `no_refresh_cookie` means this browser holds no
session at all (a first visit, cookies gone, or a page reloaded after a revoked
chain, whose refresh cookie the gateway cleared), so nothing expired:
`website/src/api/refreshOnce.ts` records that in `website/src/api/signInState.ts`,
and the two surfaces raised after that answer, the banner lead and the gateway
status capsule, say "not signed in" (the capsule with no claim about the
gateway). Any other terminal answer keeps the expiry wording, and the first 2xx
clears the flag. The sign-in sentence an auth-refused request's `ApiError`
carries and the prerequisite gate's sign-in screen are built before the refresh
answers, so they use one sentence that gives only the sign-in step, which fits
both cases, and no request waits on the refresh. Every one of them names only
the `kirocrew token` command: a gateway started off a terminal prints its
Dashboard link without a token. A 401 or 403 without the header whose
body is an HTML document came from a proxy in front of the gateway; the client
words it through `website/src/api/edgeAuthChallenge.ts` and never offers the
token flow, which could not clear it. In a top-level document that refusal also
raises the same fixed banner the gateway denial uses, with the reload instruction
and a reload button in place of the token field; it shares that banner's latch,
so the first 2xx clears it. An embedded pane raises nothing, because its message
already names where to sign in.

> **Note:** the *No token* / *Expired token* / *Invalid HMAC signature* rows above apply to `/api/*`, `/apps/*`, and non-`GET`/`HEAD` requests. A non-API `GET`/`HEAD` navigation in those same states is instead served the public SPA shell (200) so the app can cold-start its refresh flow — see *SPA Shell Bypass (cold-start recovery)*. `IP mismatch` is **not** relaxed: it remains a hard 403 (theft signal).

## SEL Audit Events

| Event | Operation | Outcome | Metadata |
|-------|-----------|---------|----------|
| Messaging link generated | `slack.dashboard_token`, `telegram.dashboard_token`, `teams.dashboard_token`, `webex.dashboard_token`, or `weixin.dashboard_token` | `ok` | `ttl=<seconds>` |
| WeChat link refused (sender not on `weixin.allowed_user_ids`) | `weixin.dashboard_token` | `denied` | `not_allow_listed`, or `no_transport` when no roster is attached |
| Request accepted | `dashboard.token_auth` | `ok` | request path |
| Request denied | `dashboard.token_auth` | `denied` | rejection reason |
| `?token=` refused, session cookie beside it authenticated instead | `dashboard.token_auth` | `query_token_rejected` | the link's refusal reason (`token expired`, `invalid signature`, `token superseded`, ...); the token itself is never logged. The request proceeds on the cookie, which grants nothing a cookie-only request would not: no exchange, no new cookie, and no `on_token_consumed` call, so a Slack challenge link refused this way opens no window. Written by the main flow and by both internal-path cookie branches (`_log_query_token_refused`); `_extract_and_validate_token` only returns the refusal reason, so each caller names the caller through `_audit_uid`, the verified peer login when a tailnet peer resolved, like the request's other rows. The request's own row follows it: `ok`, or `denied` when the cookie's peer pin does not match. The matching `gateway.log` line writes the decoded request path with `%r`, so a `%0D%0A` or `%E2%80%A8` in the link cannot start a second line. |
| Internal-route request granted (loopback `X-Internal-Secret`, or an agent-socket capability) | `internal_auth`, `source=token_auth` | `granted` | request path; caller is the peer address (empty on a unix socket, the dashboard's or the agent socket), or the verified tailnet login; `error` is `agent socket capability` for an agent-socket grant. The grant branch writes no `dashboard.token_auth` row with caller `internal` beside it, because that row would carry no fact this one lacks. An agent-socket request also carries the agent-socket gate's own `dashboard.token_auth` `granted` row (caller `agent-ipc`), which the same middleware writes earlier. The internal arm's secret refusals (no secret configured, a wrong or empty secret, a delegated caller whose record is gone) each write both an `internal_auth` and a `dashboard.token_auth` `denied` row. |
| Internal call that names no session, from a caller not placed on the host | `internal_auth.sessionless_caller`, `source=token_auth` | `would_deny` (log mode, at most one per caller and path per 600 s) / `denied` (enforce mode, every refusal) | request path; caller is `X-Internal-Caller` when in `KNOWN_INTERNAL_CALLERS`, otherwise `other` (including when absent). Enforce mode also writes a `dashboard.token_auth` `denied` row. |
| Internal call that names no session, from a process that cannot be identified | `internal_auth.sessionless_caller`, `source=token_auth` | `denied` (every refusal, both modes, every platform) | request path; `error` is `names no session; caller process not identified`; caller as above. Also writes a `dashboard.token_auth` `denied` row. |
| Internal call that names no session, from an app backend this gateway spawned | `internal_auth.sessionless_caller`, `source=token_auth` | `attributed_to_app` (both modes, at most one per app and path per 600 s) | request path; `error` is `names no session; app=<app>`; caller as above. A path that is not the app's own is refused in both modes: outcome `denied` on every refusal, `error` `names no session; app=<app>; not one of its own paths`. In enforce mode a backend on a unix socket that the host check does not admit is refused instead: outcome `denied`, `error` `names no session; app backend not verified`. Each refusal also writes a `dashboard.token_auth` `denied` row. |
| Request refused by the trusted-front layer | `trusted_front`, `source=trusted_front` | `denied` | request path; `error` is the refusal's `code`; caller is the socket's peer address; `forwarded=true` |
| Request refused at token auth on the trusted-front port | `dashboard.token_auth` | `denied` | `trusted front: <reason>`; caller is `trusted-front`; the value the front presented is never logged |
| Request admitted on the trusted-front port | `dashboard.token_auth` | `granted` | `trusted front`; caller `trusted-front` |
| SPA shell served on cold-start nav | `dashboard.token_auth` | `shell_unauth` (no token) / `shell_unauth_invalid_token` (expired/forged token) | request path. **These replace `denied`/403 for non-API `GET`/`HEAD` navigations** — any volume-based scanning/brute-force alert keyed on `denied` or 403 counts for nav paths MUST also watch these two outcomes, or credential-less probing of a remote-exposed dashboard goes invisible. A forged token on a nav serves the secret-free shell but keeps the distinct `shell_unauth_invalid_token` signal (not `ok`). |

## Security Properties

1. Persistent HMAC secret (`token_signing.key`, owner-restricted) — signed access and refresh cookies survive a process restart; `token_secret` supplies an ephemeral fallback only when the key cannot be persisted. A persisted key that exists but is shorter than 32 bytes is never accepted and is not repaired in place: the gateway boot preflight (`kiro_crew/signing_key_preflight.py`, backed by `token_secret.signing_key_health` and, for the bytes actually loaded, `token_secret.load_boot_secret`) refuses to start, logs CRITICAL and prints manual repair steps (stop the gateway and any restore, check the length, delete the file by hand, restart), and `kirocrew doctor` reports the same state, so a truncated key is a loud operator action instead of an ephemeral secret that logs every session out at each restart.
2. Dual expiry: link click expiry plus configured cookie-session expiry, enforced by `validate_token()`
3. Peer-keyed session pinning on first use — prevents token theft across networks. The pin binds to the client address (`ip:<addr>`), or — when the operator opted into `dashboard.tailscale.trust_identity` and the local daemon verified the forwarded peer — to the tailnet identity (`ts:node:<login>|<node>` or `ts:login:<login>` per `pin_scope`, ACL-tagged nodes always node-scoped). Under the Shared Crew preview, the kernel must also prove the loopback client socket belongs to `tailscaled` (`tailnet_proxy_proof.loopback_client_is_daemon`: on Linux the `/proc/net/tcp{,6}` owner uid of the client end is root's and a `tailscaled` runs as root; on macOS `netstat -anv` and `platform_compat.darwin_uid_for_pid` give the same owner uid and the daemon is a root `tailscaled` or Tailscale network-extension process; every other platform proves nothing). Without the preview, the allowlisted `whois` identity binds a `require_peer` session across restarts; the gateway does not verify the loopback socket owner. A verified login outside `allowed_logins` is denied outright. Without the Shared Crew preview an unresolved peer falls through to the token+IP path (fail-closed on identity, fail-open on availability, `rfc-tailnet-dashboard-access`). Under the preview (`KIROCREW_SHARED_CREW_PREVIEW=1`) the allowlist fails closed when no peer resolves (`tailnet.forwarded_peer_refusal`): a forwarded tailnet request (loopback peer, a tailnet address in `X-Forwarded-For`) is admitted only when the daemon's `whois` of its single forwarded address names an allowlisted login and no `Tailscale-User-Login` header disagrees; a chain, an address the daemon cannot name, a disagreeing header or a login off the list is refused (`tailnet identity unverified` or `tailnet login not allowed`). A loopback client the kernel does not prove is the daemon (every platform but Linux and macOS, a same-user daemon, a proof that raised) is such a case: its forwarded address can only refuse the request or admit it as Unknown with the address pin, never name a person, so a local token holder cannot name a tailnet person (`test_shared_crew_identity_spoof.py`, `test_shared_crew_allowlist_fail_closed.py`). A request with no forwarding header is never refused here. A `require_peer` QR link instead fails closed, enrolls one verified allowed peer on its main exchange path, and carries that HMAC-signed original `peer_key` through access cookies, refresh rotation/grace replay, and child mints. A session pinned to a tailnet identity is denied (`tailnet identity unverified`) while the daemon cannot answer and denied on signed-key mismatch after restart — never satisfiable by an unverified proxied request or whichever allowed node presents a stolen cookie first. Transient daemon failures are cached briefly. Behind a non-Tailscale tunnel the pin binds to the tunnel's loopback address and is therefore shared (reported by Security Posture).
4. Link re-exchange is allowed during the signed link window; each query-param use mints a distinct session cookie (`test_link_token_still_reusable_via_query_param_after_exchange`; `test_url_token_exchanged_for_distinct_session_cookie`)
5. Dashboard link sent via DM only — never posted in channels
6. Ordinary loopback routes require token authentication (`token_auth.token_auth_middleware()`; `test_loopback_requires_token`); internal routes have separate secret and mixed-cookie branches
7. CSRF middleware also trusts loopback — local POST requests (mcp-core API calls) bypass origin checks
8. Static assets bypass auth — error pages render correctly
9. Bounded concurrent nonces (`TokenStateManager`) — prevents unbounded memory growth while allowing active link nonces to refresh their eviction position
10. Explicit revocation via `kirocrew logout` — clears all nonces, IP bindings, and consumed tokens, and bumps the persisted revocation generation, ending every outstanding access cookie and refresh chain
11. App-token scope confinement (CWE-269) — an `app`-claim token is confined deny-by-default to its own namespace (`/apps/<name>`, `/api/apps/<name>`), less the entries its host-grants row holds for the owner until the owner approves them, + its manifest `permissions.api` allowlist, enforced at every grant point; no-op for dashboard-user tokens
12. Headless (`--slack-only`) auth parity — `start_api_server()` serves the same MCP route surface as the dashboard and mounts the same `make_route_latency_middleware → relay_ingress → deny_audit → host_validation → csrf → token_auth → sel_audit → slot_ownership` chain (then `_workflow_ready`) against the shared `_STRICT_INTERNAL_API_PATHS`/`_MIXED_INTERNAL_API_PATHS` sets. Internal MCP routes require loopback **plus** `X-Internal-Secret` (loopback alone is not sufficient for these paths — port forwarders can spoof `127.0.0.1`); `sel_audit_middleware` alone only logs and is never a substitute for the token-auth chain
