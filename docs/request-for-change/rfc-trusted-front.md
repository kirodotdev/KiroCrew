---
title: Trusted front, a listener for a front that already authenticated the owner
status: draft
author: dwu96
created: 2026-12-23
last-audited: 2026-12-23
audited-at: 60aa471934
doc-pr: 58093
implementation-prs: []
tracking-issues: [58092]
supersedes: []
superseded-by: []
---

# RFC: Trusted front, a listener for a front that already authenticated the owner

- Status: draft (no acceptance recorded). Nothing of it is on main. Claims
  about main were checked at `60aa471934`. Citations name a file and a symbol in it. Paths
  are under `src/kiro_crew/` unless they start with `docs/` or `test/`. A claim
  marked **not verified** was not read or run for this document.
- Author: dwu96
- Related asks, both parked as `tier:T4`:
  [#55320](https://github.com/kirodotdev/KiroCrew/issues/55320) names "An
  identity-aware proxy" and "a way to bind a verified identity to a Crew
  principal" as its alternative, and
  [#40775](https://github.com/kirodotdev/KiroCrew/issues/40775) names "An SSO
  proxy in front of the dashboard". This document is that binding for one
  person, the owner. It adds no accounts, no passwords and no teammates.
- Related documents: [rfc-crew-api.md](rfc-crew-api.md) (the entry port, the
  closest shipped shape), [rfc-tailnet-dashboard-access.md](rfc-tailnet-dashboard-access.md)
  (which ruled a generic trusted-proxy setting out, see section 9),
  [dashboard-token-auth.md](../system-specs/modules/dashboard-token-auth.md)
  (the spec that owns today's behaviour).

## 1. Summary

Some deployers run the gateway behind a program that has already signed the
person in: an identity-aware proxy, an ingress that does OIDC, or the
deployer's own web server. This document calls that program the **front**.

Today the gateway has no way to take the front's word. The front must either
hold one of the gateway's own secrets and mint a Crew token with it, or the
person must come through the Kiro relay, a tailnet or an SSM invite instead.

This RFC adds one listener, off by default, called the **trusted front**
listener. A request is a trusted-front request because of the socket it arrived
on, never because of anything it says. On that listener the gateway reads no
Crew credential and issues none. It admits one person, the owner, in one of two
modes:

| Mode | What the gateway trusts | Where it may listen |
|---|---|---|
| `header` | The front's statement of who the person is, in one header | Loopback only |
| `signed` | A credential the front sends, judged by a verifier an edition supplies | Loopback, or one address the deployer names |

The public core ships the listener, both modes and an empty verifier slot. It
ships no verifier. `signed` with no verifier refuses every request.

A request admitted there is the owner, with a new provenance, and is never
treated as a request from the machine itself. It is held to the same route
limits as a relayed request, and three more routes are refused (section 5.7).

## 2. Motivation

### 2.1 Current state

Token auth is not one check. The dashboard chain decides a request by how it
arrived, and only the last two rows below read a Crew token
(`token_auth_middleware` in `dashboard/token_auth.py` holds the first three and
the last):

| Branch | Claims a request by | Admits on | Can be the owner |
|---|---|---|---|
| SSM listener (`dashboard/ssm_gate.py`, `admit`) | its loopback port | a Crew invite | no |
| Direct tailnet listener (`_direct_tailnet_gate`) | a tailnet address of this machine | the Tailscale daemon's `whois` and an allowlist | yes |
| Kiro relay (`admit_relay_caller` in `dashboard/kiro_relay/admission.py`) | a handover from the in-process relay client | the person the relay verified | yes |
| Entry port (`entry_gate_middleware` in `dashboard/entry_gate.py`) | its loopback port | nothing: it marks and narrows, then the bearer is judged as usual | no: Owner routes are refused |
| Token flow (`_token_flow`) | everything else | a token signed with the gateway's own key | yes |

So "admit on something other than a Crew token" exists three times, each wired
in by hand. None of them fits a front the deployer runs:

- The relay, the tailnet and SSM each need their own network path and their own
  identity system. A deployer who already has a front does not want a second one.
- The entry port is for a reverse proxy on the same machine, but it serves the
  Crew API only, refuses every Owner route and still needs a Crew bearer
  (`entry_gate_middleware`). A dashboard cannot be served through it.
- The token flow admits whoever holds a token signed with the key in
  `token_signing.key` (`dashboard/token_secret.py`, `_get_secret`), or whoever
  can read the local secret and ask `api_token_local`
  (`dashboard/handlers/core_local_token.py`) for an owner token.

### 2.2 Problems

1. **The front must hold a gateway secret.** To let its signed-in user reach the
   dashboard, the front has to mint a Crew token. That takes the signing key or
   the local secret. The key is symmetric: whoever holds it can sign any subject
   for any lifetime. In `dashboard/token_auth_tokens.py`, `generate_token` caps
   the session lifetime Crew issues at `MAX_SESSION_TTL_SECS`. For lifetime,
   `validate_token` checks only the signed expiry. That cap does not bind a front
   that signs its own token. A deployer with many gateways copies a secret out
   of each one.
2. **The gateway cannot tell who the person is.** A token minted that way names
   the owner subject. The audit record shows the owner at the machine, not a
   person who came through the front.
3. **Such a request looks local.** A front on the same machine connects from
   loopback. If it adds no forwarding header, `is_direct_local_request`
   (`dashboard/origin.py`) answers true, so the secret-reveal and config-write
   gates open to a person on another machine. The doc comment there names this
   limit ("a proxy that strips all forwarding headers is indistinguishable from
   a local client").
4. **The remote limits do not apply.** `remote_limit_for`
   (`dashboard/kiro_relay/limits.py`) keeps a relayed person off the local token
   mint, the secrets vault, instances and shutdown. A person behind a front that
   minted its own Crew token is held to none of them.

Verified at `60aa471934`: no file under `src/kiro_crew/` contains the strings
`trusted_front` or `front_verifier`, and no document under
`docs/request-for-change/` proposes this listener.

## 3. Goals

- G1. A deployer can put a front before the gateway without giving the front any
  gateway secret.
- G2. With the feature off, which is the default, the gateway binds no new
  socket and answers every request as it does today.
- G3. Every misconfiguration stops the start, leaves the listener off or
  refuses every request, and every verifier failure refuses. None falls back
  to a weaker mode, to the token flow or to "local".
- G4. A trusted-front request is never the machine's own user, at any site.
- G5. An edition can supply the verifier for `signed` mode without the core
  knowing the credential's format.
- G6. The front's credential and identity headers reach no handler, no installed
  app and no log.

## 4. Non-goals

- **Teammates.** A verified person who is not the owner is refused with 403.
  Admitting other people is #40775 and #55320, and needs the Shared Crew
  teammate model. Nothing here blocks it.
- **Accounts, passwords, sign-in pages, OIDC or SAML in the core.** The front
  does that. Crew keeps no account list (`docs/system-specs/modules/shared-crew.md`
  calls Shared Crew "an attribution and fairness layer, not an access layer").
- **A verifier in the public core.** Whether the core should later ship a
  generic one is a separate RFC.
- **A trusted-proxy list.** No setting names peer addresses to trust, and no
  forwarding header is read to find "the real client". See section 9.
- **Refactoring the existing branches into one interface.** The SSM, tailnet and
  relay branches stay as they are. See section 9.
- **Changing the entry port, the relay, or any existing listener.** One answer
  outside the new listener narrows when it is on with a front origin
  configured: the managed browser refuses a page on that origin (section 5.6).

## 5. Design

### 5.1 Settings

All settings are environment variables. They describe the deployment, not
anything an operator edits while the gateway runs. `workload_identity.py` set
this precedent and gives the same reason in its module comment. No settings
route can write them, and the dashboard cannot turn the listener on.

| Variable | Meaning | When it is wrong or missing |
|---|---|---|
| `KIROCREW_TRUSTED_FRONT_MODE` | `off`, `header` or `signed` | Unset or empty is `off`. Any other value is `off`, with one warning |
| `KIROCREW_TRUSTED_FRONT_PORT` | The listener's port, 1024 to 65535 | With a mode set: the gateway does not start |
| `KIROCREW_TRUSTED_FRONT_BIND` | One IP address to bind instead of both loopback addresses. An address that is not loopback needs `signed` mode | Not an IP address, or not loopback in `header` mode: the gateway does not start. An address the `bind_address` policy refuses: loopback, with one warning |
| `KIROCREW_TRUSTED_FRONT_OWNER_SUBJECT` | The front's own name for the owner | Unset or empty: the listener opens and every request is refused, with one warning at start |
| `KIROCREW_TRUSTED_FRONT_SUBJECT_HEADER` | The header that carries the front's name for the person. Default `X-Forwarded-User` | Not a header name: the gateway does not start |
| `KIROCREW_TRUSTED_FRONT_ORIGINS` | Comma-separated browser origins the front serves the dashboard on | Empty: no browser origin is accepted. Not an origin: the gateway does not start. An origin the `dashboard_origins` policy refuses: left out, with one warning |

Two rules cover every row. An unknown mode means off. A mode that is set with
a value that cannot be served stops the gateway's start, so a deployer sees the
mistake at once and no request is ever served under a guess. No value, and no
combination, widens what a correct configuration allows.

### 5.2 The listener

The listener follows the entry port (`start` in `dashboard/entry_gate.py`),
with these rules:

- **Which servers open it.** `start_dashboard` (`dashboard/server.py`) opens it,
  for the regular and the headless gateway. The API-only server
  (`start_api_server`, `--slack-only`) opens no trusted-front listener.
- **Ports.** The port must differ from the gateway's own port, the entry port
  and the SSM port (`configured_port` applies the same rule to the entry port).
- **`header` mode binds loopback only.** With no bind address set, the listener
  binds `127.0.0.1` and, where the machine has one, `::1`, so no other process
  can hold the other loopback family on that port. `KIROCREW_BIND` does not
  move it. A headless gateway already forces loopback for its own listener
  (`bind_address` in `dashboard/headless.py`); this listener does the same in
  every mode of running.
- **`signed` mode may bind one other address.** Only
  `KIROCREW_TRUSTED_FRONT_BIND` can name it, and the value is asked of the
  `bind_address` policy through `bind_permitted` (`dashboard/urls.py`): a
  refused address binds loopback. `KIROCREW_BIND` never implies it.
- **`owns` matches the address and the port.** A request belongs to this
  listener when its local port is the listener's port and its local socket
  address is one the listener bound (`EntryGate.owns` is the model). For a
  wildcard bind in `signed` mode, any local address of that family on that
  port matches. A request whose socket address cannot be read is refused with
  400, as on the entry port (`EntryGate.can_read_socket`).
- **A setting that cannot be served stops the gateway's start.** That covers a
  port outside the range, a port another listener uses, a port that cannot be
  bound, and the bind, header-name and origin mistakes in section 5.1. A bad
  `dashboard.entry_port` does the same (`EntryPortError`).

Known limits of the listener:

- **No listener guard.** The entry port has one for Windows
  (`_arm_entry_listener_guards` in
  `dashboard/server_runtime/listener_claims.py`) and a
  "closed while the gateway runs" state (`GateRef.close`). This listener has
  neither. On Windows a failed accept closes the port until the gateway
  restarts.
- **No probe-path exemption.** The liveness paths in `PROBE_PATHS`
  (`dashboard/origin.py`) are served without a credential on the gateway's own
  port. They are not exempt here. A health check uses the gateway's own port.

Why `header` mode cannot use a wider address: `bind_address_for`
(`dashboard/urls.py`) calls a wide bind safe because token auth "is mounted
unconditionally", so a wider bind "never exposes an unauthenticated surface".
A listener that reads no Crew token and believes a header removes that reason.
On a wide bind, anyone who can reach the port could say they are the owner.

### 5.3 Where it sits in the request path

Two layers, as the entry port has.

**The marker layer** is a middleware just inside the entry gate in
`_install_dashboard_middlewares`
(`dashboard/server_runtime/middleware_chain.py`): outer to the deny-audit
boundary, both web-origin routers, the Host redirect, Host validation, CSRF and
token auth. Most of the sites in section 5.8 run before or outside token auth,
so a mark set in token auth would be too late. The layer is installed only
when a mode is in force. With the mode unset, empty or `off`, the chain holds
no such layer and the gateway's start does not import the feature's module.
For a request the listener owns, the marker layer does this, in order:

1. Makes the request the rest of the chain serves: a copy whose
   `request.remote` is the constant `trusted-front`, which is not an address,
   with a request mark read by one predicate in `dashboard/origin.py`, as
   `is_entry_request` reads the entry port's. The identity headers are taken
   off this copy and their values kept for admission: the subject header in
   `header` mode, the headers the verifier declared in `signed` mode. A request
   whose headers cannot be rebuilt without them is refused with 400.
2. Refuses a request that the relay ingress already admitted. Two gates never
   both own one request.
3. Refuses a header that authenticates a process on this machine
   (`LOCAL_CREDENTIAL_HEADERS`), a path that is not in canonical form, a
   strict internal path and every route no remote caller reaches (section 5.7).
4. Applies the `Host` rule (section 5.6). This runs before the web-origin
   routers, so an app web origin or a relayed-Crew browser origin cannot be
   reached through this port by naming it in `Host`.

Step 1 is the relay's rule. `_serve_handover` (`dashboard/kiro_relay/ingress.py`)
serves a relayed request with `request.remote` set to `RELAY_REMOTE`, and the
comment on `RELAY_REMOTE` (`dashboard/kiro_relay/caller.py`) says why: it is
"not an address, so no loopback-trusting check ... can read a relayed request as
local". The same holds here, for the same sites. aiohttp resets `request.remote`
on a later copy, so no layer inside may copy the request again without carrying
the constant; the spec records this for the relay and a test pins it.

**Admission** is in token auth's `middleware`, before `_token_flow`, beside the
SSM and tailnet branches. It decides the request in full and returns. No
trusted-front request reaches `_token_flow`, so no cookie, `?token=`, bearer,
tailnet peer or loopback address is weighed, and no Crew cookie is set on the
response.

### 5.4 Admission

Admission reads only what the marker layer copied. It refuses unless every line
below holds.

| Check | `header` mode | `signed` mode |
|---|---|---|
| The owner subject setting is not empty | required | required |
| The identity is present | The subject header appears exactly once | The verifier returned a subject before its timeout |
| The subject is the owner's | Equal to the owner subject setting | Equal to the owner subject setting |

- **Exact match.** Subjects are compared byte for byte, as received: no
  trimming, no case folding, no Unicode normalization. A prefix, a different
  case or a look-alike character is a different person.
- **Never empty equals empty.** An unset owner subject refuses every request
  before any comparison is made, a request with an empty header included.
- **Nothing the front presented is logged.** Not the subject, not a credential.
  An admitted request is filed under the gate's own label, and a refusal's
  audit row says which check failed.
- **Two namespaces.** The owner subject setting is the *front's* name for the
  owner. It is not the dashboard's owner subject, which comes from
  `KIROCREW_OWNER_ID` or is `local-app` (`relay_owner_subject` in
  `dashboard/kiro_relay/admission.py`). Admission compares in the front's
  namespace and publishes in the dashboard's.

What an admitted request publishes is what `admit_relay_caller` publishes for
the relayed owner, so every owner gate decides as it does for the owner:

| Request key | Value |
|---|---|
| `user` | the dashboard owner subject |
| `app` | empty, and present |
| `auth_token` | empty: no Crew credential authenticated this request |
| `is_dashboard_user` | true |
| `auth_from_query_token` | false |

`api_auth_me` (`dashboard/handlers/auth_refresh.py`) answers `auth_method:
"trusted_front"` for such a request. Today it answers `tailnet_direct` or
`token`.

**Every admission refusal is one answer: 403 `trusted_front_refused`.** That
covers an unset owner subject, a missing or repeated subject header, a subject
that is not the owner's, `signed` mode with no verifier, a credential the
verifier refused, and a verifier that raised or timed out. The caller learns
only that the front cannot open this Crew. Which check failed is in the audit
row, where the deployer can read it and a caller cannot.

The marker layer's own refusals, each with one audit row:

| Case | Status | Code |
|---|---|---|
| The connection's socket address cannot be read | 400 | `trusted_front_socket` |
| The headers cannot be rebuilt without the identity headers | 400 | `trusted_front_header_invalid` |
| `Host` not allowed on this listener (section 5.6) | 403 | `trusted_front_host` |
| A route limit (section 5.7) | 403 | that limit's code |

### 5.5 The verifier slot

`signed` mode asks an edition's verifier. The slot is a new `PlatformContext`
field, `front_verifier` (`platform/context.py`).

```python
@dataclass(frozen=True)
class VerifiedFront:
    subject: str
    expires_at: float | None  # epoch seconds; None when the credential has no end


class FrontVerifier(Protocol):
    def credential_headers(self) -> tuple[str, ...]:
        """Names of the request headers this verifier reads. Fixed for the process."""

    async def verify(self, headers: Mapping[str, str]) -> VerifiedFront | None:
        """The verified caller, or None to refuse."""
```

Rules of the interface:

- **The verifier names its headers.** The core cannot know which header carries
  an edition's credential. The verifier declares the names, and the core asks
  for them on each request, in the marker layer and again in admission. The
  marker layer passes it only those headers, and removes them from the request.
  A verifier that declares none can verify nothing.
- **Reserved headers.** A verifier may not declare a header the core reads
  itself: `Host`, `Origin`, `Referer`, `Cookie`, `Content-Length`,
  `Content-Type`, `Content-Encoding`, `Transfer-Encoding`, `Connection`,
  `Upgrade`, any header whose name starts with `Sec-WebSocket-`, and the local
  credential headers (`LOCAL_CREDENTIAL_HEADERS`). Names are compared without
  case. A declaration that holds one of these, or a name that is not a header
  name of at most 64 characters, is unusable as a whole, and `signed` mode
  then refuses every request.
- **No credential terms in the signature.** Nothing about the credential's
  format crosses the interface. What goes in is header values. What comes out
  is a subject and an optional expiry. The answer may be the core's
  `VerifiedFront` or any object that carries a string `subject` and an
  `expires_at`.
- **Off the event loop.** `verify` must not block the loop; the note at the top
  of `token_auth_middleware` gives the reason. The core awaits it under a fixed
  timeout (proposed: 5 seconds).
- **Every failure refuses.** `None`, an exception, a timeout, an empty subject,
  or an expiry already in the past: the request is refused with the one
  admission answer. So is a request that sends a declared header more than
  once or sends none of them, an answer that does not carry a `subject` and an
  `expires_at` or whose `subject` is not a string, and an answer whose expiry
  is a boolean, is not a number, or is NaN or infinite. Nothing falls back to
  `header` mode or to the token flow.
- **The default verifies nothing.** The public default adapter declares no
  headers and returns `None`. A standalone install in `signed` mode refuses
  every request.

What the verifier cannot do: turn the listener on, choose its port or address,
or name the owner. Those are deployment settings it does not read or write. The
platform's security-floor check covers `PolicyAuthority` only
(`docs/system-specs/modules/platform-context.md`, "ADD-only security floor"),
so nothing in the platform stops a companion verifier from answering yes to
every credential. That is acceptable only because of the sentence before this
one: a verifier that says yes to everything still admits only on a listener the
deployer opened, and only the subject the deployer named.

Contract cost, checked against main:

- `CONTRACT_VERSION` stays 1. The comment above it says every seam added before
  launch landed under v1 with no bump.
- The field must have a consumer in the same pull request and must not be in
  `RESERVED_SLOTS`; `test/test_platform_cpp_seam_coverage.py` fails otherwise
  (the `RESERVED_SLOTS` comment states both arms).
- Only `build_default_context` (`platform/bootstrap.py`) builds the context, so
  a new required field breaks no companion that starts from it.
- A default adapter in `platform/defaults.py`, the Protocol beside the other
  runtime interfaces, and the field table and the "Contract versioning" seam
  list of `platform-context.md` are updated with it.

### 5.6 Origin, Host and redirect

A browser behind the front sends the front's public origin, and often the
front's public `Host`. Three barriers on main would refuse or misroute it, and
each gets one rule that applies only to a request this listener owns.

- **Origins.** `check_origin` reads the shared `app["allowed_origins"]` set. The
  front's origins are not added to that set. They are honoured as an `Origin`
  only for a request this listener owns, the way `_ssm_origins_for` adds the
  SSM origins only for a request on the SSM port, and for the reason given
  there: the shared set is read by every listener. For such a request they are
  the whole allowed set: the gateway's own origins are not served on this
  port. Each configured origin is asked of the `dashboard_origins` policy
  through `origin_permitted` (`dashboard/urls.py`) when the settings are read.
- **A missing `Origin`.** On a mutating request or a WebSocket upgrade it is
  refused. `check_origin` trusts a missing `Origin` only from a loopback peer;
  on this listener `request.remote` is not an address, so that branch is closed
  by construction. This is what a relayed request gets today.
- **`Host`.** It must name the host of a configured origin, or the address the
  connection arrived on (for a loopback address, `localhost` too). The port in
  `Host` is not compared. Anything else, a missing `Host` included, is refused
  with 403 `trusted_front_host` by the marker layer. `check_host` then applies
  the same rule to a request this listener owns: a configured origin's host,
  the arrival address, or `localhost` for a loopback address, and no other.
- **The canonical redirect** (`build_host_canonical_redirect` in
  `dashboard/server_runtime/security_middleware.py`) is skipped on this
  listener, as it is for the relay and SSM. Otherwise the browser would be sent
  to the gateway's own loopback name.

The front's origins have two more readers. The managed browser's navigate gate
refuses a page on this dashboard's own origins (`_own_origins` in
`dashboard/handlers/browser_ops.py`). It refuses the front's origins too, on
every listener, because they name this dashboard whichever listener asks. With
no `dashboard.url` set, the WakaTime sign-in takes its callback address from
`X-Forwarded-Host` when that host is an allowed one (`_forwarded_host` in
`dashboard/handlers/wakatime.py`). For a request this listener owns, the
front's origins take the place of the shared set: the allowed hosts are theirs
and the loopback names every listener allows (`build_allowed_hosts` in
`dashboard/urls.py`). With no front origin configured, no forwarded host is
honoured there.

### 5.7 Remote limits and credentials

A trusted-front request is held to the route boundary a relayed request is
held to, and to the three routes listed under the table. The table is the
relay's, read through `remote_route_limit` and
`is_local_credential_path` (`dashboard/kiro_relay/limits.py`), plus
`LOCAL_CREDENTIAL_HEADERS` and the gateway's strict internal set.
`remote_limit_for` itself is not reused: it takes a `RelayCaller`, and its codes
and sentences say "relay".

| Limit | What it refuses | Code |
|---|---|---|
| Local only | A strict internal path, any local credential header, or a request the relay ingress admitted | `trusted_front_local_only` |
| Instances | `/api/instances` and everything under it | `instances_disabled` (kept: the dashboard already reads it as "no instances here") |
| Local credentials | The local token mint, sign-in link mints, refresh rotation, the secrets vault, app secret exchange and registration, webhook bearers, the relay viewer | `trusted_front_local_credential` |
| Shutdown | `/api/shutdown` | `trusted_front_shutdown_refused` |
| Path form | A path not in canonical form | `trusted_front_path_noncanonical` |

Three routes beyond the relay's table are refused on this listener only, with
`trusted_front_local_credential`:

- `POST /v1/crew/owner/grants`. It hands out a client secret for another
  listener, the entry port, which honours it after the front's session ends.
- `POST /api/auth/logout`. It reads the Crew cookies it is sent, revokes them
  and answers `Set-Cookie`.
- `POST /api/security/redacted-value`. It answers, in plain text, a
  credential that was removed from an agent's reply, as the secrets vault
  answers a stored one.

Credentials on this listener:

- **No Crew credential is read.** A valid owner cookie, `?token=`, bearer or
  refresh cookie on this listener changes nothing.
- **An app credential is not read either.** This is the relay's rule
  (`admission.py`: a credential a relayed request carries is never "turned into
  an app scope"). The tailnet listener chose the other way: `_direct_tailnet_gate`
  sends an app token to the token flow "so the app keeps its scope". The cost
  of the relay's rule is stated in section 8.
- **No Crew credential is issued.** No `Set-Cookie` leaves. The entry port's
  token exchange (`api_token` in `dashboard/crew_api_entry_grants.py`) answers
  404 anywhere but the entry port, so it is refused here too. The route
  limits in the table above refuse the link mint routes. `_caller_bounds`
  (`dashboard/handlers/_shared_access.py`) is the second layer, and it needs
  an edit. Today it returns a zero lifetime only for a direct tailnet or SSM
  request. For any other request with no published token, it returns
  `MAX_SESSION_TTL_SECS` with `no_refresh`. A trusted-front request must get
  zero there too, so `_caller_bounds` must also read the request mark beside
  those two tests, as the class 5 table in section 5.8 lists.
- **No token-free path.** The paths token auth serves without a credential
  (`dashboard/token_auth_paths.py`), the liveness probes included, are not
  served without admission here (section 5.2, known limits).

Each limit answers 403 with its code and writes one audit row. The marker layer
applies them, so a limited route is refused before admission runs.

### 5.8 Every class of site the gate must teach

A front on loopback need not send a forwarding header. So every test on main
that reads only the peer address sees "this machine", and every site that
names a gate does not know this one. The classes below are every class found at
`60aa471934`. Each names how it is covered and which sites belong to it. The searches that
produced the sites are at the end of this section, so a reviewer can run them
again; the implementing pull request repeats them and lists each site with its
test.

**Class 1: tests that read the peer address alone.** Covered by construction:
`request.remote` is `trusted-front`, not an address (section 5.3, step 1), so
each answers "not local" with no edit. A later copy of the request would read
the socket's peer again but keeps the mark, so a site that decides "this
machine's own user" and could see such a copy reads the mark as well. Each
site still gets a test through the listener.

| Site (file, symbol) | What it decides | Read for this document |
|---|---|---|
| `shared_crew/identity.py`, `derive_principal` | Loopback and not forwarded gives the local operator | read |
| `dashboard/token_auth.py`, `_token_flow` (internal-path branch) | A loopback peer may present `X-Internal-Secret` | read; not reached, admission returns first |
| `dashboard/handlers/updates_step_up.py`, `_loopback_peer` | Update step-up "is local" | located by search |
| `dashboard/handlers/computer_use.py`, `api_computer_use_frame` | The desktop frame route | located by search |
| `dashboard/handlers/external_terminal.py`, `api_terminal_external_grant` | External terminal grant | located by search |
| `dashboard/handlers/core.py`, `_local_cli_caller_refusal`, `api_shutdown` | Local CLI caller; shutdown | located by search |
| `dashboard/handlers/core_local_token.py`, `api_token_local` | Owner token for a local process | read |
| `dashboard/handlers/relay_viewer.py`, `_local_main_refusal` | Relay viewer local route | located by search |
| `dashboard/handlers/search_segment.py`, `api_search_segment` | A local-only route | located by search |
| `dashboard/handlers/updates_channel.py`, `api_update_revalidate` | Update channel revalidate | located by search |
| `apps/local_caller_sdk.py`, `is_local_internal_caller` | "Local caller" for the app SDK | located by search |
| `dashboard/origin.py`, `check_origin` | A missing `Origin` is trusted from loopback | read |
| `dashboard/origin.py`, `check_host` | A missing `Host` is allowed from loopback | read |
| `dashboard/origin.py`, `is_https_request` | `X-Forwarded-Proto` is honoured from a loopback peer | read; edited, see below |
| `dashboard/tailnet.py`, `_forwarded_peer_candidate`, `is_forwarded_tailnet_request` | A forwarded tailnet peer | located by search |
| `dashboard/kiro_relay/ingress.py`, `_serve_handover` | A relay handover must arrive on loopback TCP | located by search; refused earlier, section 5.3 step 2 |

`is_https_request` needs an edit for the opposite reason. With a peer that is not
an address it would ignore `X-Forwarded-Proto`, and a front ends TLS the way a
loopback proxy does. So it honours `X-Forwarded-Proto: https` for a request
with the mark. Its callers set Crew cookies or build redirect addresses
(`_set_access_cookie` and `_set_refresh_cookie` in
`dashboard/handlers/auth_refresh.py`, the WakaTime OAuth handlers,
`_prefix_origin` in `dashboard/instance_pane_relay_route.py`). The cookie
routes and instances are refused on this listener. The WakaTime callback also
takes its host from `X-Forwarded-Host` there, under the rule in section 5.6.

**Class 2: the three request predicates.** `is_direct_local_request`,
`is_host_forwarded_request` and `is_proxied_request` (`dashboard/origin.py`)
each learn the new mark, as they learned the entry port's: never direct local,
never host-forwarded, always proxied. 46 call sites in 27 files read the first
two (search 2 below). None of them changes.

**Class 3: the origin barriers.** `check_origin`, `check_ws_origin`,
`check_host` and the canonical redirect. Section 5.6. Two more sites read the
dashboard's origins outside these barriers; they are the last two rows of the
class 5 table.

**Class 4: the web-origin routers.** `build_app_web_origin_middleware`
(`apps/app_web_origin.py`) and `build_relay_origin_middleware`
(`relay_viewer/browser_origin.py`) are built with the SSM gate so they can
refuse by socket. Here the marker layer's `Host` rule
runs before both, so neither is reachable on this listener.

**Class 5: sites that name a gate.** Each needs an edit and a test.

| Site (file, symbol) | What it does for an existing gate | Decision here |
|---|---|---|
| `dashboard/server_runtime/security_middleware.py`, `audit_actor` | The audit label names the relayed person | Names the trusted-front caller |
| same file, `_make_csrf_middleware` (`_judged_by_its_bearer`) | The CSRF bearer exception is withheld from SSM, tailnet and relay | Withheld here too |
| same file, `build_host_canonical_redirect` | Skipped for relay and SSM | Skipped here |
| `dashboard/origin.py`, `_ssm_origins_for` | Per-listener origins | A sibling for this listener |
| `dashboard/crew_api_owner_cards.py`, `_run_plan` | The remote route limit applies when relayed | Applies here |
| `dashboard/crew_api_auth.py`, `_refused_app_credential`, `_wrong_path` | An app credential is honoured, and explained, only on a direct local request or the entry port, never when relayed | Not reached: no bearer is judged here. Both still answer "not local" |
| `dashboard/crew_api_embed.py`, `from_this_machine`; `dashboard/routes/local_authorization.py`, `_refused` | "Direct local and not relayed" | Not from this machine |
| `dashboard/crew_api_entry_grants.py`, `api_token` | The entry grant exchange answers 404 off the entry port | Stays refused; no edit |
| `dashboard/handlers/members_access.py`, `_audit_teammate_denied`, `_audit_teammate_read` | Audit label of a relay teammate | Does not apply: no teammate on this listener |
| `dashboard/handlers/relay_viewer.py`, `api_relay_viewer_crews`, `api_relay_viewer_crews_seen`, `api_relay_viewer_browser_open` | Refused to a relayed caller | Refused by the route limit (section 5.7), before a handler runs. The handlers' own test stays the relay caller's; no edit |
| `dashboard/handlers/remote_control.py`, `_view`, `api_remote_control_put` | A relayed caller sees the state but cannot turn Remote Control off | The same here. The refusal keeps the relay's code, `relay_remote_control_refused`, which the dashboard already reads |
| `dashboard/handlers/auth_refresh.py`, `api_auth_me` | `auth_method` | `trusted_front` |
| `dashboard/handlers/_shared_access.py`, `_caller_bounds` | Zero lifetime for tailnet and SSM mints | Zero lifetime here |
| `dashboard/instance_pane_relay.py`, `_mint_peer_key`; `dashboard/token_auth_paths.py`, `_exact_method_bypass`; `dashboard/token_auth.py`, `_check_pin`, `_peer_key_for_request` | Entry-port carve-outs | Not reached: no token flow, no instances, no token-free path |
| `apps/routes_listing.py`, `handle_list_apps` | App listing for an SSM guest | Does not apply: the caller is the owner |
| `shared_crew/routes_identity.py`, `_tailnet_person`; `shared_crew/teammate_access.py`, `_tailnet_collaborator` | Tailnet person lookups | Does not apply: no tailnet peer |
| `dashboard/handlers/wakatime.py`, `_forwarded_host` | `X-Forwarded-Host` is honoured when its host is one the shared origin set allows | For a request this listener owns, the front's origins take the shared set's place (section 5.6) |
| `dashboard/handlers/browser_ops.py`, `_own_origins` | The managed browser refuses a page on the shared origin set | It refuses the front's origins too, on every listener (section 5.6) |

For this table the lines around each hit were read, except the entry-port
carve-outs row and the tailnet person lookups row, which were located by
search. For the relay viewer row, each handler's test of the relay caller was
read. The last two rows name no gate on main, so none of the three searches
below finds them.

**Class 6: identity and provenance.** Section 5.9.

**Class 7: long-lived responses.** Section 5.10.

**Class 8: header hygiene.** Section 5.11.

The searches, run at `60aa471934` over Python files under `src/kiro_crew/`:

1. Peer-address tests: `is_loopback\(` with `request.remote` as the argument,
   then every other `is_loopback\(` call read for a request-derived argument.
   18 request sites in 13 files, plus `derive_principal`.
2. Predicate callers: `is_direct_local_request\(|is_host_forwarded_request\(`.
3. Gate names:
   `auth_tailnet_direct|is_ssm_request|published_relay_caller|DIRECT_PEER_REQUEST_KEY|is_entry_request|auth_ssm|kiro_relay_caller|is_relay_request`.
   29 files.

Sites marked "located by search" were found by these searches and their
enclosing symbol read; their bodies were not read line by line. A site added to
main after `60aa471934` is not in the tables.

### 5.9 Identity, provenance and audit

- **A new `Provenance` member**, `TRUSTED_FRONT` (`shared_crew/contracts.py`).
  `KIRO_RELAY` cannot be reused: its comment defines it as named by the Kiro
  relay.
- **The principal** has the local operator's id, as the relayed owner's does
  (`relay_principal` in `shared_crew/identity.py`), with the new provenance. So
  the owner at the machine and the owner behind the front are one person with
  one budget, and every gate that requires `LOCAL_OPERATOR` still refuses the
  second.
- **People.** `_people_principal` maps the relayed owner back to the local
  operator so the stored entry does not flip with whichever tab spoke last. It
  does the same for this provenance.
- **`_derive_actor`** returns this principal before `derive_principal` is
  reached, with the remote transport and a device label for the gate.
- **Persisted records.** `Principal.from_dict` reads an unknown provenance as
  `NONE`. An older build reading a record a newer build wrote loses the value
  and nothing else. This is a one-way addition to a stored format; section 7.
- **Readers of provenance.** These list members and each needs a decision in
  the implementing pull request (located by search, bodies not read):
  `crew_mode.py`, `collaborators.py`, `lifecycle.py`, `routes_invites.py`,
  `teammate_access.py`, `audit.py` and `memory_changes.py` under
  `shared_crew/`, `dashboard/handlers/memory_kiro.py` and `acp/kas_memory.py`.
- **Audit.** An admitted request is filed under the gate's own label,
  `trusted-front`, and counts as proxied (always true here). A refusal's row
  carries its code or, for admission, which check failed. No value the front
  presented is logged.

### 5.10 Long-lived responses

A WebSocket or an event stream outlives the request that opened it. The rule:

- `signed` mode, the verifier returned an expiry: the response is closed at
  that time.
- `signed` mode, no expiry: the response is closed after a fixed cap (proposed:
  15 minutes; not a setting).
- `header` mode: no expiry and no re-check. The front's statement has no
  lifetime, and the front ends the session by closing its connection.

The rule also covers a response body that is sent after its handler returned,
such as a file download: it ends when its credential does.

Re-verifying is not offered. A stream holds only the credential it started
with, so a second look can learn nothing but "expired", which the expiry
already says. The transport is closed the way `run_with_reverify`
(`dashboard/tailnet_direct.py`) closes one when a person is removed. The page
then reconnects through the front, which sends a fresh credential. That the
page reconnects without a session-expired state is **not verified**; it is an
exit criterion of phase 3.

### 5.11 Header hygiene

- On this listener, the subject header and every header the verifier declared
  are removed by the marker layer before any barrier, auth layer or handler
  runs (section 5.3). Admission reads the copied values.
- On every other listener those headers are never read. A request on the main
  port that carries them gains nothing.
- The app proxy forwards request headers to an installed app's backend and
  drops only a fixed set (`_PROXY_STRIP_HEADERS` in `apps/routes_proxy.py`).
  Without the removal above, an app's backend would receive the front's
  credential.
- No log line, audit row, error body or `repr` holds a credential value.

### 5.12 Governed and LTS builds

- **Off in an LTS build.** The feature is an unkeyed edition lock: one more
  control in `UNKEYED_LOCKS` (`edition_locks.py`), read through
  `local_enable_locked`. In an LTS build the mode is ignored and the listener
  never opens, and no policy can turn it on, because the control has no
  governance key. In an `oss` build the call answers false and the settings
  alone decide. `docs/system-specs/modules/platform-context.md`, "Local
  switches with no governance key", lists the controls that work this way
  today.
- **A governance key is separate work.** A key that lets a policy turn the
  feature on in an LTS build is not part of this change (Q6).
- In a build that has a policy, the `signed` bind address is asked of
  `bind_address`, and each origin of `dashboard_origins` (sections 5.2 and
  5.6).
- The LTS gate (`dashboard/lts_gate_middleware.py`) sits inner to token auth
  and only narrows. It applies to an admitted trusted-front request unchanged.

## 6. Migration plan

Each phase is one pull request, safe to ship alone and safe to drop.

**Phase 0: this document.** Docs only.

**Phase 1: the listener that admits nobody.** The mode, port and bind settings,
the listener in `header` mode on loopback, the marker layer with the peer
rewrite and the mark, the three predicates, the `Host` rule for the listener's
own address, the skipped canonical redirect, the route limits, the refusal of
local credentials and the LTS lock. Admission refuses every request.

Exit criteria:

- With the mode unset, or unknown, no extra socket is bound, and a request on
  the main port that carries `X-Forwarded-User` is answered exactly as before.
- A port outside the range, a port another listener uses, a bind value that is
  not an IP address, and `header` mode with a bind address that is not
  loopback each stop the gateway's start.
- In an LTS build the mode is ignored and no socket is bound.
- With the mode set, every request on the listener is refused. The request the
  marker layer hands on has a `request.remote` that is not an address, and the
  three predicates answer never local and always proxied for it, with and
  without forwarding headers. (Each class 1 site is tested through the
  listener in phase 2, once a request can reach a handler.)
- `test/test_entry_gate.py` and the SSM, tailnet and relay suites pass
  unchanged. `test/test_dashboard_server_composition_contract_reach.py` pins
  the default chain, which holds no marker layer, and passes unchanged: the
  layer is installed only when a mode is in force.
  `test/test_trusted_front_boot_path.py` and `test/test_trusted_front_port.py`
  pin both: with the mode unset, empty or `off` the module is not imported and
  the chain has no such layer, and with a mode in force the layer sits just
  inside the entry gate.

**Phase 2: `header` mode.** The owner subject, subject header and origins
settings, admission by the subject header, the published keys, the provenance,
audit, the other origin rules, `auth_method`, the other class 5 edits and the
refusal of the three routes listed under the table in section 5.7
(`POST /v1/crew/owner/grants`, `POST /api/auth/logout`,
`POST /api/security/redacted-value`). Blocked on Q1: without `header` mode
this phase ships everything except admission by the subject header, because
phase 3 needs the rest. No mode value then admits a caller before phase 3.

Exit criteria:

- Wrong case, a prefix, a look-alike character, a non-breaking space after the
  value, two header values and an empty header are each refused. An ASCII
  space or tab around the value is removed by HTTP parsing before the gateway
  reads the header, so it is not part of the value compared. An unset owner
  subject refuses a request whose header is empty.
- A valid owner cookie, `?token=`, bearer and app token on the listener are not
  read, and no `Set-Cookie` leaves.
- A cross-origin POST is refused; a POST and a WebSocket upgrade with a
  configured origin pass; the main port's `allowed_origins` is unchanged.
- A handler behind the listener, and an installed app's backend, see no subject
  header.
- The actor's provenance is `TRUSTED_FRONT`, never `LOCAL_OPERATOR`, and a
  route that requires the local operator refuses.
- The dashboard page behind the listener shows no session-expired state.

**Phase 3: the verifier slot and `signed` mode.** The `signed` mode value, the
bind address off loopback, the `front_verifier` field, its default, admission
through it, header removal by declared names and stream expiry. Until it
lands, `signed` is an unknown mode and opens no listener.

Exit criteria, all with a stub verifier that compares an opaque string:

- `signed` is accepted as a mode value. A bind address off loopback that the
  `bind_address` policy permits is bound, one it refuses binds loopback, and an
  LTS build ignores `signed`.
- No verifier, a verifier that raises, and one that exceeds the timeout each
  refuse, and none admits through `header` mode.
- A stream opened with a credential that expires in a few seconds is closed at
  expiry, and so is a response body still being sent after its handler
  returned.
- No log or audit line holds the credential value.
- `test/test_platform_cpp_seam_coverage.py` and
  `test/test_cpp_wiring_standalone.py` pass.

The owning spec gets a section in `dashboard-token-auth.md` beside
"Relay-delivered requests", and the settings are documented in the packaged
configuration guide, in the phase that ships each.

## 7. Backward compatibility

- **Default off.** With `KIROCREW_TRUSTED_FRONT_MODE` unset, the gateway binds
  nothing new and no request is decided differently. Phase 1 has a test for
  each half.
- **No existing setting, route, cookie or token changes.** With the listener on
  and a front origin configured, the managed browser refuses a page on that
  origin, on every listener (section 5.6).
- **One one-way door.** A record written with the new provenance is read by an
  older build as `NONE` (section 5.9). Nothing is lost but the label. After a
  downgrade, records written while the listener was in use show no provenance.
- **Additions other code may come to depend on.** The six variable names, the
  `front_verifier` slot, the `trusted_front` values of `auth_method` and
  provenance, and the refusal codes. Each is hard to rename once shipped.
- **A start that now stops.** A gateway whose environment already holds one of
  the six variable names with a mode set and a value that cannot be served will
  not start. No released build reads these names, so only a new deployment can
  meet this.

## 8. Security considerations

**What each mode trusts.**

- `header` mode trusts three things: that only the front can connect to the
  listener, that the front signed the person in, and that the front sets the
  subject header itself and drops any copy a client sent. The gateway checks
  none of the three. It can only fix where the listener is.
- `signed` mode trusts the verifier's judgment of the credential, and the
  deployer's choice of owner subject. It does not trust the network path: a
  process that can reach the listener but holds no valid credential is refused.

**The local-process risk of `header` mode.** Any process on the machine can
connect to a loopback port and send a header. In `header` mode that process is
the owner, with no secret. Today a local process needs the local secret to
become the owner: `api_token_local` checks loopback, then the secret, then the
calling process itself (`local_owner_bootstrap_provenance` in
`member_memory_auth.py`). Which local processes may read that secret is a live
question here: main carries two reverted attempts to keep it from app backends
(`AGENTS.md`, "A tightened credential rule sweeps the clients outside this
repo"), and
[rfc-app-backend-scoped-dashboard-proxy.md](rfc-app-backend-scoped-dashboard-proxy.md)
is accepted to remove that access. `header` mode gives the owner's reach to
every local process, an installed app's backend and a command an agent runs
included, with nothing to read first. On a host that runs either, it undoes the
boundary that RFC draws.

The rule that follows: **use `header` mode only on a host where the gateway is
the only tenant and the front is the only other process that can reach
loopback** (for example a container that runs the gateway alone, with the front
in a sidecar that shares its network namespace). On any other host use
`signed` mode. The gateway cannot check this rule, so the configuration guide
and the start-up log line state it. Whether Kiro Crew's sandbox stops an agent
command from connecting to a loopback port is **not verified** (Q2); the rule
above does not rely on it.

The remote limits bound the damage but do not remove it. Through the listener
itself, a process that became the owner this way is given no Crew token,
cannot read the secrets vault, reveal a hidden value or shut the gateway down,
and is never "local".
It can do everything else the owner does from a remote tab. That includes the
general config routes, `/api/config/kirocrew` and `/api/config/theme` among
them: they ask for the owner and not for a request from this machine, so an
owner admitted here writes those settings as a relayed owner does. Channel
settings are read-only there, as for every remote session. It also includes
the next point.

**The gate fences requests, not what the owner starts.** The gate itself
issues no Crew credential. But an owner admitted on the listener can still
open the integrated terminal and define processes the host runs (an MCP server
definition, an agent spec), when those features are on, as the relayed owner
can on main. Such a process runs on the host as the gateway's user. It is not
a request on the listener, so the gate does not fence it, and it can then ask
for an owner token as a local process. So, in both modes, a front must be
trusted as much as the owner is.

**The front's credential reaches the gateway on every request.** In `signed`
mode a gateway that is compromised holds a live credential. A verifier should
accept only a credential issued for this gateway, and a deployer should not
forward one that other services also accept. The core cannot check either,
because it does not know the format.

**A verifier is edition code in the admission path.** Section 5.5 says why a
permissive verifier cannot widen the deployment settings.

**An app page through the front runs as the owner.** Because an app credential
is not read (section 5.7), a request an installed app's page makes through the
front is admitted as the owner, not held to the app's scope. On the main port
that request carries the app's own token and is scoped. This is the relay's
behaviour today, and the cost of not reading any Crew credential on the
listener. Q3 asks whether to follow the tailnet listener instead.

**CSRF.** The front's own session is the ambient credential. A page on another
site can make the browser send a request to the front, which forwards it with
the person's identity. The origin rules of section 5.6 refuse it: its `Origin`
is not a configured one, and a mutating request with no `Origin` is refused.

**Review weight.** No automated security lane is armed for these files: the
Sensitive Change Review's globs (`.github/scripts/sensitive_change_review.py`)
and the Security Scope Review's surface
(`.github/workflows/security-scope-review.yml`) do not name the dashboard auth
path. Green checks on the implementing pull requests will not mean a security
review happened. A person has to do one.

## 9. Alternatives considered

- **Keep minting Crew tokens in the front.** No code. The front holds a
  symmetric gateway secret, the gateway cannot name the person, and the request
  can read as local (section 2.2).
- **A trusted-proxy list with forwarding-header depth.**
  [rfc-tailnet-dashboard-access.md](rfc-tailnet-dashboard-access.md) rejected
  this as "the classic footgun of this problem space" that "can only relay an
  identity claim, never verify one". This design differs in three ways. Trust
  attaches to a socket the deployer opened, never to a peer address or a header
  on the main port. No forwarding header is parsed to find a client. And
  `signed` mode verifies. `header` mode is still a relayed claim, which is why
  it is held to loopback and to the rule in section 8.
- **Widen the entry port.** It is already a loopback port for a proxy. But its
  contract is "arriving on the entry port grants nothing" (`dashboard/entry_gate.py`
  module comment), it serves the Crew API alone and it refuses Owner routes.
  Admitting the owner there would reverse an accepted decision for its existing
  users.
- **A method on `DashboardContributor` instead of a new slot.** It would be a
  method addition with no new field. `DashboardContributor`
  (`platform/interfaces_runtime.py`) mounts routes, runs services and supplies
  the operator's sign-in handler and form defaults. Its routes sit in the same
  chain, behind token auth. A verifier decides whether token auth admits a
  request at all. Folding
  it in would hide an inbound-authentication seam inside a route contributor,
  and a companion that only wants routes would inherit it.
  `AgentIdentityProvider` was kept apart from `IdentityProvider` for a like
  reason (its doc comment in `platform/interfaces.py`).
- **Use the `IdentityProvider` slot.** #40775 points at it. It is the operator
  sign-in slot (status line, pre-launch checks, credential watch), and its
  `whoami` and `issuer` are reserved and unread (`RESERVED_METHODS`). It
  authenticates the gateway's operator to an identity system, not an inbound
  request.
- **One gate interface for SSM, tailnet, relay and this.** The three existing
  branches publish the same request keys by hand, and 29 files name them. A
  shared interface would remove that. It is a refactor of working security code
  with no user-visible gain, so it is left out. If it is done first, this
  design becomes its fourth implementation and nothing in sections 5.1 to 5.12
  changes.
- **Ship a generic verifier in the core.** It would make `signed` mode usable
  by a standalone install. It also makes the core choose a credential format
  and a key distribution method. Left for its own RFC.
- **Config fields instead of environment variables.** `dashboard.entry_port` is
  a config field. A config field is one more thing to prove the settings route
  cannot write. Which fields that route may write was **not verified**.
- **Start without the listener when a setting is wrong.** It would keep the
  owner's own access when one variable is mistyped. But the front would then
  meet a closed port with no word on why, and a deployment could run for a
  long time believing it was configured. Stopping the start is what a bad
  `dashboard.entry_port` does.
- **A policy key now.** In an LTS build only a remote policy may turn a control
  on. Adding a key touches the governance catalog and its tests. The unkeyed
  lock keeps the feature off there with one row, and a key can replace it
  later without changing anything else here (Q6).

## 10. Open questions

- **Q1. Is `header` mode worth shipping at all?** It is the cheapest mode and
  the one section 8 warns about. Phase 2 is blocked on this question. Without
  `header` mode, phase 2 ships everything except admission by the subject
  header, no mode value admits a caller before phase 3, and the listener then
  always needs a verifier.
- **Q2. Can a sandboxed agent command connect to a loopback port?** Not
  verified. Phase 2 runs the probe from an agent shell and from an app backend
  and records the answer in the spec.
- **Q3. App credentials on the listener.** The relay's rule (not read; an app
  page's request runs as the owner) or the tailnet listener's (an app token
  goes to the token flow and keeps its scope).
- **Q4. The two fixed numbers.** A verifier timeout of 5 seconds and a stream
  cap of 15 minutes are proposals, not measurements.
- **Q5. The dashboard page.** It reads no `auth_method` today (searched under
  `website/src`). The refresh route is refused on this listener, so the page
  may show a session-expired state. Phase 2's exit criterion covers it; whether
  it needs a frontend change is not known.
- **Q6. A governance key for LTS builds.** This change locks the feature off in
  an LTS build with no key (section 5.12). Whether an LTS deployment should be
  able to turn it on by policy, and under which key, is separate work.
