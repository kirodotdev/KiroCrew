# Connections

Third-party account connections: the provider registry and its tiers, the mint
endpoints a card drives, where credential custody sits, warm prewarming, owner-only
disconnect, the automated L0/L1 gates, and the manual L2 gate. The subsystem is
`src/kiro_crew/connections/` (`registry.py`, `mint.py`, `warm.py`, `status.py`,
`connect_rollback.py`, `access_token.py`, `ownership.py`, `oauth_clients.py`,
`tool_aliases.py`, `alias_record.py`,
`l0_probe.py`, `l0_drift.py`, `l0_record.py`, `l1_smoke.py`, `tool_test.py`, `warm_runtime/`, and
`control_plane/`), plus `dashboard/handlers/connections.py`,
`dashboard/handlers/connections_access_token.py` and `website/src/pages/connections/`.

The dashboard half is one page and the owners beside it, all in
`website/src/pages/connections/`. Each owner has one job, neither imports the page,
and nothing outside the page imports an owner (`ConnectionsPage.owners.test.tsx`):

| File | Job |
|---|---|
| `ConnectionsPage.tsx` | The import path: the list, the two groups, the links that name a card, and which panel or dialog is open. Re-exports what callers import |
| `ConnectionsPageCard.tsx` | One card: the word, the one button, the menu, the waiting line |
| `ConnectionsPagePanel.tsx`, `ConnectionsPageTools.tsx` | What **Manage** opens: the facts, the buttons, the tools |
| `ConnectionsPageSetup.tsx`, `providerForms.json` | The setup dialog, and the pages and words of each provider's own form |
| `ConnectionsPageStatus.tsx`, `ConnectionsPageFeedback.tsx`, `ConnectionsPageCopy.tsx`, `ConnectionsPageTip.tsx` | Shared pieces: the status word and logo tile, the line an action leaves, copy buttons, the warning icon (`PrerequisiteTip`) |
| `connectionsPageCardState.ts` | What state a card is in (`connectionStateFor` and the OAuth, mint and grant folds it reads) |
| `connectionsPageView.ts` | What that state looks like: the word, the button, and the six Google products as one card |
| `connectionsPageOutcomes.ts` | The line for each way a sign-in or a Disconnect ends |
| `useConnectionsPageState.ts` | The queries and polls, the premint, the mint reconciliation |
| `useConnectionsPageActions.ts` | Connect, Cancel, Disconnect, Test, the relay, the access token |
| `useConnectionsPageTabs.ts` | The browser tab a press opens before the address is known |
| `connectionsPageApi.ts` | The access-token calls and the row fields that go with them |

A new rule for a card's state goes in the state module, new markup in the file that
draws it, and a new page action in the actions hook.

The `control_plane/` and `vendors/` subtrees are connector-campaign slices rather
than this subsystem's OAuth-grant plumbing. Their current contracts include the
[capability-manifest](connector-capability-manifest.md) (which also holds the
conformance owner map), [GitHub](connector-github.md),
[Microsoft Graph](microsoft-graph-runtime.md), and [Zoom](connector-zoom.md)
specs.

**Kiro Crew never holds a connection's credential.** kiro-cli owns the OAuth chain
end to end; Kiro Crew observes grant presence by `stat`, and every rule below follows
from that boundary. The credential-boundary detail lives in
[`../architecture/design-notes/mcp-oauth-ownership.md`](../../architecture/design-notes/mcp-oauth-ownership.md).

One thing that looks like an exception is not one. A provider whose MCP server
refuses dynamic client registration (`auth.mode: "preregistered"` in the
registry — GitHub, Asana, the six Google Workspace entries and Slack today) needs an OAuth **app** an operator registered
in the vendor console, and a confidential app comes with a `client_secret`. That
secret is the operator's *application* credential, not any user's grant: the
grant still lives with kiro-cli and nothing here reads it. Kiro Crew keeps the
secret in the encrypted vault (`CONNECTIONS_<SLUG>_CLIENT_SECRET`) as the source
of truth and writes it into the emitted agent spec as `oauth.clientSecret` only
because that file is the one thing kiro-cli reads — **the same footing the
existing `headers` secrets have: vault is truth, the spec is a projection.** The
projection is owner-only on POSIX: every agent-spec write lands at `0o600` (an
existing file keeps its owner bits and loses group/other), so the plaintext is
never readable by another local user. Moving the secret off disk entirely needs a
kiro-cli runtime secret channel and is tracked in #10702. See
"Pre-registered OAuth clients" below.

One thing IS an exception, and the user chooses it: a personal access token pasted on
a card that takes one. It is the user's own credential, kept in the same vault and
projected the same way. See "Access token instead of a sign-in" below.

## Status and cancel

How a Connections card learns whether a provider is actually authorized, what a
Cancel releases, and what the mint audit trail records about each route.

### The two axes a card needs

A card asks two independent questions, and conflating them is what produced the
original defect:

| Axis | Question | Source |
|---|---|---|
| Reachability | does the endpoint answer? | `/api/mcp` (a real kiro-cli handshake) |
| Authorization | does kiro-cli, or (while chats run on KAS) Crew's KAS grant vault, hold a grant? | `/api/connections/status` (this note) |

The status probe carries no OAuth token — kiro-cli owns token custody and Kiro
Crew stores no credential — so a remote OAuth server answers it with 401 and the
gateway reports `needs_auth`. **Two different situations produce that identical
answer**: a provider nobody has authorized, and a provider authorized *outside*
the dashboard, which the runtime calls fine and which raised no `mcp_oauth`
banner here. Reachability alone cannot separate them, which is why a provider
with no token file could wear a Connected badge and an authorized one could sit
on "not verified".

**Static-header entries: the reachability probe presents what the runtime
presents.** A remote entry may authorize with a static header whose value
carries a `${VAR}`/`${env:VAR}` reference — a documented config form kiro-cli
resolves at session runtime. The `/api/mcp` probe resolves those references
through the gateway rewriter's declared-env expander
(`mcp_gateway.rewriter._expand_env_placeholders`): same regex, same
credential-filtered source view (`is_secret_env_key`, `is_credential_env_key`
and `scrub_agent_denied_env` names are misses), and an unresolved reference is
left literal for kiro-cli parity. So a header that authenticates in a session
authenticates in the probe. A still-unresolved reference is **not a supplied
credential**: a 401 against it reports `needs_auth` rather than a
rejected-credential error whose remediation advice would be to delete a working
header. Probe-error redaction keys on the values the probe actually sent —
including each individually resolved placeholder value, since a partially
expanded header (`${TOKEN}${MISSING}`) sends a value a server can echo only a
fragment of — so an error echoing a *resolved* secret is scrubbed by the
exact-value layer, not left to the generic credential-shaped scanners alone.

`GET /api/connections/status` answers the authorization axis only. It reports
`grantPresent` — a local, network-free stat of kiro-cli's OAuth artifact
directory (the paired token + registration files; presence only, the bytes are
never opened) — plus `connectedSince`. It runs **no HTTP request**: adding a
second reachability probe would duplicate `/api/mcp` and give the card two
verdicts about the same fact that can disagree.

**Known limit — the badge claims authorization, not liveness.** `grantPresent`
is a statement about kiro-cli's local artifacts, and those artifacts outlive a
revocation performed AT THE PROVIDER: the tokenless reachability probe answers
`needs_auth` either way, so a remotely-revoked grant keeps its Connected badge
until the runtime actually fails a call (or the artifacts are removed locally).
The inverse direction — a grant present but the badge stale-downgraded —
self-heals within one 30-second poll.

**Proactive shared-grant signal.** When a provider's grant is present, the feed
also reports whether the SAME OAuth artifacts are configured by another entry
(`grantSharedWith` names those entries; `grantSharedUnconfirmed` says the census
could not read every source, so an empty list is "could not confirm" rather than
"sole owner"). This asks the same grant-identity rule `remove_provider_entry`
uses — one definition of grant identity (`ownership._module_artifact_key`) — of
the registry pair, read-only here with no lock or purge. It is the narrower
question the feed needs (is the REGISTRY pair shared) rather than the full
per-owned-key purge analysis a Disconnect runs, so the two cannot disagree on
what grant identity means. The card can say a connection is backed
by a shared grant, and that a local disconnect/reconnect keeps that shared token
rather than forcing fresh consent, WITHOUT the user first attempting a Disconnect
and reading the refusal. It is only the sharing fact; forcing a new sign-in on a
shared grant still means revoking at the provider.

The explicit **Check now** action is the opt-in liveness check and does not change the
badge's polling contract. On a card that uses an access token it runs the gateway's own
check of that one server (`POST /api/mcp/probe/{name}`), the same as **Retry**: Kiro Crew
holds the token, and kiro-cli, which may not be installed, is not asked. A refused token
then shows as **Sign in needed** at once. An answer with no
tools shows the no-tools warning, as below. For every other card, owner-only `POST /api/connections/test` starts a
promptless kiro-cli ACP session, so bearer injection stays inside kiro-cli. Its
native `/mcp` result establishes whether the provider initialized and completed
`tools/list`; native `/tools` then identifies which of that provider's tools the
active agent actually exposes. It returns `usable`, `no_tools`, or `failed` with
a stable `code` and `toolCount`, always as HTTP 200. Invalid request and owner
denials retain their existing non-2xx machine-coded JSON contracts. The action
never calls a provider tool, never reads grant bytes, and does not alter mint,
warm-process, or OAuth-guard state.

Status vocabulary, all judged from local facts:

| `status` | Means |
|---|---|
| `connected` | a grant exists for this provider |
| `awaiting_consent` | no grant, but a mint is in flight (`minting`/`waiting`) |
| `not_connected` | no grant and nothing pending |

Every row also carries `authKind`, how the card is or would be connected (`"token"`
while its entry refers to a stored access token, else `"oauth"`), and
`accessTokenSupported`, whether the card may offer a token. A token row is
`connected` / `access_token` while the token is stored and `not_connected` /
`access_token_missing` once it is gone from the vault. It carries none of the sign-in
fields (`needsClientConfig`, `backendLacksOauth`, `mintFailure`, the shared-grant
fields), because no OAuth grant or client decides anything about it. As for a grant,
`connected` says the token is there, not that the provider still takes it.

`accountLabel` is deliberately **absent**. Kiro Crew never sees a provider
credential, and neither the unauthenticated handshake nor the runtime's
notifications carry an account identity, so there is nothing truthful to report;
inventing a label locally would put an unverified identity on the card.

### The mint contract is preserved, not replaced

`POST /api/connections/mint` and `GET /api/connections/mint?slug=…` keep their
existing contract, with one additive optional field: the POST reserves a row and returns
`{ok, slug, state, token}`, the GET is the card's authoritative feed for a
card-initiated mint (`idle|minting|waiting|granted|failed|expired`, with
`oauth_url` only while `waiting`), and the frontend keeps polling it at its own
cadence. Approval-URL ownership stays with the mint engine.

Both are behind the owner gate (`require_owner_dashboard_request`): the GET's
view carries the row `token` and the consent `oauth_url`, so a caller the POST
refuses is refused the poll too, and a Shared Crew teammate passes both. Each
refusal writes a `denied` audit row: `connections_mint` for the POST,
`connections_mint_state` for the GET. The Connections
page stops asking when the GET answers the gate's refusal, read from the body
code alone. A 403 `owner_only` without `X-Auth-Required` stops that provider's
read; a 401 `stale_session_reauth` stops them all. Every other failure keeps
the two-second poll. The page has no timer for a refused tab. It asks again:

- when a sign-in may have changed the caller (`mc-caller-changed`: a sign-in in
  this tab's banner, the desktop app's sign-in, a sign-in in another dashboard
  tab, or another dashboard tab opened with a `?token=` link);
- when a token pasted into the stale-owner banner is accepted but leaves the
  prompt up (`owner_ok` false). Only the mint-state reads ask again, here and in
  the other tabs (`mc-mint-state-caller-changed`); every other kept refusal stays;
- for the provider whose Connect in this tab passes the gate. The mint POST's 2xx
  also drops the refusal the api client kept for that provider's state read, and
  for no other read;
- after a 403, once for a provider whose sign-in waits again.

Some changes send no such signal, so a provider the gate now lets this tab see
shows no approval link until you reload the tab (or, once that sign-in no longer
waits, press its Connect): the owner id changing while the tab is open, and a
sign-in by a `?token=` link opened on a page that is not the dashboard.

A caller change drops the page's approval link at once. Either caller-change
event bumps a caller generation that is part of the mint feed's query key, with
no placeholder, so the card shows no link until the new caller's read answers,
and a late read for the old caller lands in a key nobody reads (`gcTime: 0`). A
refusal that answers a read a caller change overtook stops nothing.

A refused read does not cancel this tab's local wait ("Waiting for approval").
It hands the wait to the status feed instead: once a status read that started
after the refusal returns, the provider moves from the tab's local waits to the
status-fed ones, so the status feed ends the wait when the sign-in ends. A 403
hands over that provider; a stale 401 hands over every local wait. There is no
cancel and no timer. The handed-over wait keeps its attempt (whether its Connect
added the entry, and the row token) until the status feed ends it, so a Cancel
pressed meanwhile still disposes that sign-in and takes away only the entry its
Connect added.

The MCP Servers row's sign-in (`McpRowSignIn`) polls the same GET. It ends its
poll on the gate's refusal, while it waits for the link and while the link is
shown: it clears the link and shows "Sign this tab in as the configured owner,
then press Sign in again." (`pages.overview.mcpTab.sign_in_link_owner_only`)
for a 403, or
the stale-session sentence for a 401. Every other failure keeps the poll. It
does not listen for a caller change: a link already shown stays until the next
poll the gate refuses, and once its 150-poll authorize cap is spent it stays, as
on main.

The POST, like `POST /api/connections/test`, refuses a registry provider the
gallery hides (`registry.is_visible`, the predicate behind `get_visible_providers`)
with the same 400 `unknown_provider` as an unknown slug, so a stale tab or a
hand-built request cannot start a sign-in or a Test session for it. Cancel and
Disconnect still reach every registry provider, so a grant stored before its
provider was hidden stays revocable.

Before each screen the cold mint runs the same discovery step the chat banner
runs (`approve_discovered_oauth_endpoint`, see [security](security.md)), so a
configured server whose own authorization server advertises the consent URL's
exact host and path is not refused for its PKCE values.
A cold mint whose URL is rejected by `oauth_url_contains_credential` disposes
that dedicated process, protected PID, and ephemeral spec, then creates one
fresh dedicated attempt with a new provider OAuth state. The retry keeps the
caller's row token, so the initiating tab continues to own the result. A second
rejection is terminal and surfaces the existing `failed` / `mint_url_rejected`
state; no other failure class retries. Beside `reason: mint_url_rejected` the GET
may carry an optional `rejected_endpoint`, present only when the rejected endpoint
can be named; the naming rules are in [security](security.md). Warm URLs pass the same credential gate
before they become adoptable. A rejected warm claim is released, so a later
Connect follows the cold path and reaches this single retry owner rather than
carrying a second policy in the warm engine or dashboard handler.

A cold mint whose kiro-cli cannot start names the cause for the card. A failure
with no reason of its own records the coarse `mint_<exception type>` (for example
`mint_acperror`), which the card shows as its generic setup failure. A spawn
refused with the `kiro_cli_missing` tag records `mint_kiro_cli_missing`. Any
other such failure of the readiness wait (an `ensure_ready` error, for example,
or the `_MINT_READY_TIMEOUT_SECONDS` deadline) then asks kiro-cli whether it is
signed out, through `kiro_prerequisite.kiro_signed_out_confirmed()` (its
`whoami`, see [acp-client](acp-client.md)). That runs after the dedicated process is released
and outside the mint table's lock, and a True answer records
`mint_kiro_cli_signed_out`, so the deadline can end there rather than at
`mint_timeouterror`. A disproved stored grant keeps `mint_grant_unproven` (see
below), and the outcomes of the wait for the server's report,
`mint_server_failed` and `mint_process_gone`, come after kiro-cli started:
none of them is asked about, except kiro-cli turning MCP off for the session
(below). The
card shows `mint_failure_kiro_cli_missing` (Connect needs kiro-cli installed and
signed in) for the signed-out reason only, where kiro-cli is installed. Kiro Crew
ships no kiro-cli, so the missing reason names no install step: on a card that
"MCP sign-in by Kiro Crew" would serve (`crewSignInOffered`) it names that
preview with its link (`mint_failure_turn_on_crew_sign_in`), and otherwise says
plainly that Kiro Crew cannot sign in to that server on this machine yet
(`mint_failure_sign_in_unsupported`). A pre-registered provider, an
entry with an `oauth` block or headers, and a chat backend other than KAS have
no sign-in path without kiro-cli outside that preview (#55278). The
verdict comes from kiro-cli, never from the error's text: a remote server's own
401 can sit in the same stderr tail. A failure anywhere else in the mint (the
spec write, the URL gate) keeps its coarse reason.
Decision:
[2026-11-16](../../decisions/2026-11-16-a-signed-out-kiro-cli-gets-the-connect-cards-sign-in-message.md).

A refused sign-in ends the attempt. kiro-cli answers the loopback callback before
it exchanges the code, so a code the provider rejects never lands a grant: kiro-cli
reports it only as a `server_init_failure` frame for that server and closes the
listener. The cold watcher reads its held process's frames on every grant poll, and
the warm reaper reads each adopted row's session (`fail_refused_sign_ins`), so the
row turns `failed` / `mint_sign_in_rejected` within one poll instead of waiting out
the TTL, and the card says the provider did not accept the sign-in. A grant on disk
still wins over the frame, because a server can fail its own start after a good
exchange. That grant is kiro-cli's, as the row's watcher reads, on every
backend: a warm row is a kiro-cli sign-in, and a Connect that signs in on the KAS engine
never adopts one, so the reaper does not read the vault. So a refused row means no grant was observed or proven, and the card fences
any grant files still on disk the way it fences `mint_grant_unproven`: a reconnect
whose check disproved the stored grant does not read Connected beside the refusal.
A return address relayed from the card holds that tab's wait when the
card's approval URL came from a `waiting` mint and it had none (after a reload the
waiting card comes from the status feed alone), so the attempt's verdict replaces
the "Return address delivered" line. A chat banner's sign-in gets no such wait,
even beside a waiting mint: the banner is patched in place with its own verdict,
and a wait would fence it off. A failed attempt re-reads the status feed at once,
as a granted one does, so its stale `awaiting_consent` does not hold the card on
waiting until the next poll.

The status endpoint is **additive** and never mints: it observes the mint table
to distinguish `awaiting_consent` from `not_connected`. Its one write is the rollback
below.

### A refused first Connect leaves nothing behind

A card's first Connect is two requests: `POST /api/mcp/custom` adds the provider's
entry, then `POST /api/connections/mint` starts the sign-in that runs on it. The
entry comes first because the sign-in needs it, so a user who pressed Deny used to be
left with an entry nobody signed in to: a server in every new chat that cannot work,
and a card that was neither connected nor new.

`connections/connect_rollback.py` takes that entry out again.
`api_mcp_custom_add` notes each enabled entry that is exactly what a card writes (a
visible provider's slug and url, nothing beside `scopes`), and a mint for that slug
within 60 s claims it as its own. Both polls, `GET /api/connections/mint` and
`GET /api/connections/status`, call `undo_refused_connects()` before they answer.
When the claimed attempt's row is `failed` because the person said no, it
removes the entry from Kiro Crew's `mcp.json` under the MCP config lock, rebuilds the
agent spec, and audits `connections_connect_undone`. The status row then equals the
one before Connect, without `mintFailure`; the mint row keeps its reason, so the page
that waits can still say what happened.

A row says the person said no in one of two ways: the reason
`crew_oauth_callback_access_denied`, or `declined` beside `mint_sign_in_rejected`. That
second reason covers every refusal, a failed token request included, so the engine's
own text decides (`mint.consent_declined`): it must begin `OAuth authorization failed:
access_denied`, which an engine writes only for what the browser brought back. The same
code from the token request is the provider's answer and not the person's, and keeps the
entry, as any other code does. `declined` stays on the row and is not in the poll's answer.
kiro-cli's own engine does not report a refused callback: it asks for a token with no code
and reports that failure, so a sign-in it runs keeps the entry and the card its Disconnect.

It keeps the entry whenever that could lose something: the entry was there before this
Connect (a refused **Reconnect**), it no longer equals what the Connect wrote, a
sign-in was granted since, or a grant store holds a sign-in. While the config or a grant
store cannot be read, the entry stays and the next poll asks again. A removal that did not
happen is audited as an error and not tried again; the card keeps its Disconnect. Any
other end (`expired`, a process that died, a provider that could not be reached or
answered with any other error) keeps it too, because it says nothing about what the user wants; Disconnect removes those.
The record is in memory: after a gateway restart nothing is known to be new, and
nothing is removed.

### connectedSince is source-backed

The timestamp is stamped when a provider is **first observed to hold a grant**,
persisted in `<data home>/connections/connected-since.json`, and forgotten the
moment the grant is gone. Nothing is fabricated at render time.

Two rejected alternatives, and why:

- **kiro-cli's artifact mtime.** A token refresh rewrites it, so the card would
  silently re-date an old connection to the last refresh.
- **Stamping on render.** That invents a clock reading with no lifecycle meaning
  and would restart on every gateway boot.

Pruning happens in the status read rather than in a disconnect path, which keeps
the record self-healing: an entry whose **grant** is gone stops being reported on
the next read, and re-authorizing starts a fresh clock. The trigger is the grant,
not a card action — a local-only Disconnect removes the MCP entry while kiro-cli
keeps the grant, so the timestamp survives and reconnecting continues the original
clock, which matches what the Disconnect copy tells the user it does not do for
them. A read-only home is tolerated — the timestamp is supplementary, so the card
omits the row rather than failing the status read.

**An unreadable grant lookup is not an absence.** `Path.is_file()` swallows
`OSError` and answers `False`, so an EACCES or a stalled mount would otherwise
look identical to a revoked grant and prune a timestamp nothing can reconstruct.
The status module therefore resolves three states — present, absent, and
indeterminate — from ONE stat per paired artifact (via the layout's single
source, `grant_artifact_paths`), never `grant_present()` followed by a
diagnostic re-stat: two passes race, and a transient failure clearing between
them reads as definitive absence. ENOENT-family answers are definitive absence;
any other `OSError` makes that artifact unknowable. The pair combines: either
artifact definitively absent decides the pair, a remaining failed stat makes it
indeterminate. An indeterminate read preserves whatever is stored, stamps
nothing new, reports `grantPresent: false` with `grantIndeterminate: true` and
reason `grant_unreadable`, so no card upgrades an unreadable state into a claim.
`grant_present` itself is unchanged — it is shared with the mint engine, where a
bool is the only sensible answer — and the discrimination lives in the status
module alone. Stats only; no artifact is opened, so token bytes never reach
this path.

**A stamp that cannot persist is not published.** On a read-only home the
sidecar write fails; a freshly stamped connected-since then exists only in this
process's memory, and publishing it would re-date the connection to each poll's
own clock. The reconcile therefore drops unpersisted fresh stamps from its
returned map (loaded entries are persisted truth and stay reportable), and the
card simply omits the row.

**The acted-on observation is SEL-audited.** Stamping a first-connect timestamp
is the credential-store observation this module acts on — it becomes a persisted
record and a Connected badge — so it emits one
`connections_status.oauth_grant_presence` audit event (registered in
`hooks._AUDIT_ONLY_READ_IDS`), mirroring the mint engine's `mcp_grant.grant_observed`
convention: audited on the acted-on transition only (never once per poll
sweep), best-effort rather than fail-closed because the artifacts are stat-ed,
never opened; an SEL outage leaves a warning, not a failed status read. A stamp
that failed to persist is not audited, because nothing was acted on.

### Cancel releases what a mint holds

`POST /api/connections/cancel` disposes the in-flight mint through the mint
engine's ownership API (`cancel_mint`), releasing the dedicated kiro-cli process,
its loopback listener, its protected PID and its ephemeral spec.

Before this, only a cancelled **new** connect did anything server-side, and only
indirectly: the card uninstalled the entry it had just created. A cancelled
**reconnect** or a stateless wait dropped the local wait and left the mint held
until its TTL expired — a real leak for a flow the user had abandoned.

The split of responsibility is deliberate:

- **The endpoint** disposes the mint and touches **no MCP config**.
- **The page** keeps owning the config decision, because it is the only side that
  knows which kind of attempt this was: a cancelled new connect uninstalls the
  entry it created, while a cancelled reconnect keeps the working connection.

A sign-in the provider turns away ends the same way. When a **new** connect is
declined (`callback_refused`, any provider error code) or not accepted
(`mint_sign_in_rejected`), the page removes the entry that attempt added, and says
"Nothing was added." only once the gateway confirms the removal. These are the only
two ends of a mint that touch configuration: a timeout, a lost process and every
other failure keep the entry, so **Sign in** can try again.

`token` fences a stale tab: the mint table is keyed by slug, so a sibling tab
connecting the same provider *replaces* the row, and a cancel carrying its own
row token refuses to dispose a row that is no longer its. A cancel with no token
disposes whatever row is current — a caller that never held a token cannot
distinguish rows, so its intent is only "cancel this provider". The call is
idempotent (`dropped=false` when nothing was live).

The card **does not await** the dispose. Disposal waits on a child process
shutdown, bounded only by the gateway's ~10s shutdown timeout, so awaiting it
would leave Cancel un-actioned and re-clickable for that whole window. The
withdrawal the user asked for is local and happens immediately; the dispose is
fire-and-forget bookkeeping that follows, and its rejection is swallowed so a
gateway failure never surfaces as a Cancel that appeared not to work.

### Mint outcome telemetry

Every `connections_oauth_mint` audit event records the facts of its route
directly: `reason=validated_grant` when an on-disk grant was re-verified and
proven usable without spawning a fresh consent flow, and `url_minted=<bool>` on
a completed spawn — `True` when the dedicated kiro-cli spawn produced an
approval URL, `False` when it found no challenge (an open endpoint, or a grant
that landed concurrently).

**The cold mint waits for the server's own report.** Readiness drains MCP start-up
frames for about a second, and a remote server that runs OAuth discovery and
client registration first (Atlassian) asks for sign-in after that. So the kiro-cli
route drains the session until the spec's server reports, inside the same
`_MINT_READY_TIMEOUT_SECONDS` deadline, and only a server that reports ready
counts as an open endpoint, and only for a provider that may be one: a registry
provider that needs an operator-registered OAuth client (`registry.is_preregistered`)
never is, so its server reporting ready without asking for a sign-in (a server that
challenges only at its first tool call) ends `failed` with
`reason=mint_no_sign_in_request` and audits as an error instead of `granted`. An
owner-added server (a `pinned` entry) keeps the open-endpoint reading. The card's
line for that reason names the MCP sign-in by Kiro Crew switch, with a link to it,
only on a row that turning the switch on would serve: the status feed sets
`crewSignInOffered` beside `backendLacksOauth` when the preview is off, this build
does not lock feature previews (`edition_locks.local_enable_locked`), chats run on a
backend the gateway bridge reaches (`crew_oauth.serves_backend`), Crew's
sign-in holds that provider's kind of grant, and the provider's configured entry,
when there is one, is one the bridge would serve (`crew_oauth.bridge_serves_entry`:
no credential header of its own). Elsewhere it says the server did not ask
for a sign-in and that connecting again will not change that, with no link; like every
Connect failure line it is the card's one feedback line, replaced by the next
Connect. The chat's Connect card (`connection.connect`) keeps the mint's `reason`
in its poll evidence, fails with the code `mint_no_sign_in_request` for that
reason (every other failed poll keeps `authorization_not_completed`), and reads the provider's status row to choose what it offers
(`noSignInOutcome` in `website/src/cards/ConnectionNoSignInNotice.tsx`): the
switch's line and link on a `crewSignInOffered` row; the line that connecting
again changes nothing, with no Try again, where a press runs the same kiro-cli
mint again or the mint refuses it; its own recorded text with no Try again where
the provider left the feed or got connected (the card's state check refuses the
press); no line and Try again while the read is pending; and its recorded text
with Try again when the read failed or Crew's own sign-in now holds the provider.
Every refresh frame re-reads that row while the card stays shown. A Connect card
for a pre-registered provider whose OAuth app is not entered shows that app's form
in its body (`ConnectionConnectBody` in `website/src/cards/ConnectionAppSetup.tsx`):
the Connections page's form (`OAuthAppPanel`), for a Google product with the
other Google products listed after it so one Save sets up all six. The card reads
the provider's status row (the read above), shows the form while the row carries
`needsClientConfig`, and holds its Connect button until it does not; a card not
pressed yet also holds it while that read is out. The flag is the status feed's:
it is unset for a provider whose record the registry (`Provider.client_id`) or the
environment completes, and for one whose sign-in the mint refuses for another
reason (`needsCrewSignIn`, `crewSignInNotOwned`), so such a card shows no form and
its press gets the gateway's own answer. A read that failed shows an `ErrorNotice`
with the hand-off, beside the form when one is open, and holds nothing. The form writes through
`PUT /api/connections/oauth-clients/{slug}` as on the Settings page, and each write
the gateway takes re-reads the row; the card's plan stays the mint and its poll, so
the agent that proposed the card sees neither half of the app. A form that holds
unsaved input, a shared Google Save that missed a product, or a save the agent
spec did not follow (`agent_spec_rewritten: false`, reported through
`OAuthNotAppliedContext`), stays shown after the card's own provider has its app,
so its notice and its retry are kept. Connect is offered beside a form kept
only for its notice; while a form holds unsaved input or an unfinished shared
Save, the card holds Connect too (`ConnectionDraftHoldContext`), since a
connected card shows no body and the input would be dropped. `list_change_kinds` lists the slugs the gallery shows as
the `enum` of the kind's `slug`, and the agent prompt tells the agent to propose
the card in the turn the user asks for something in a service with no tools. A server that reports a failure, or asks for sign-in
with no usable URL, ends `failed` with `reason=mint_server_failed`; a kiro-cli
process that exits first ends `mint_process_gone`; a server that never reports
ends `mint_timeouterror`. kiro-cli fails closed when it cannot read the account's
MCP governance setting (its `GetProfile` call fails): it starts no MCP server for
the session and says so in a `_kiro.dev/mcp/governance_disabled` frame. The wait
ends on that frame (`McpSessionReport.governance_off`) with
`mint_server_failed`, and the gateway log names the governance cause, instead of
waiting out the deadline for a server that never starts. A signed-out kiro-cli
fails that read too, so this one failure still asks `whoami`, and a True answer
records `mint_kiro_cli_signed_out`. When a check has disproved the stored grant, each of
those three ends `mint_grant_unproven` instead, so the card keeps its
unproven-grant fence (see below). The route a Connect took is derivable from those
fields; no separate label is emitted. A latency-tier vocabulary belongs to the
warm-runtime seam (a URL already held; an activation on a shared warm process)
and ships with that seam, where its routes exist as code and its consumers
exist as dashboards.

Note that `Provider.tier` in the registry (1–3) is provider *categorization* and
is unrelated to mint latency.

### A grant on disk is not a grant that works

`grant_observed` (the artifact-pair stat both this module and `mint.py` share)
answers "does the pair exist", never "does it still work". The pair survives a
provider-side revoke and a dead refresh token exactly as it survives a live
one, because nothing in that stat asks kiro-cli to actually use it. Reporting a
mint `granted` on presence alone let a Connect click on an already-configured
provider flip the card to Connected instantly, only for the explicit Test
action's real authenticated check to reveal the pair was already dead and the
card to fall back to "not authorized" — a lie the card told for however long it
took the user to notice.

So a Connect or Reconnect mint that finds an existing artifact pair no longer
reports `granted` on that alone. It spawns the identical single-server
ephemeral session a fresh mint would spawn, and asks kiro-cli's own `/mcp` +
`/tools` — the same promptless, model-free command pair the Test button already
uses, classified through the same predicate (`tool_test._classify`) so both
surfaces agree on what "usable" means. A `usable` verdict reports `granted`
with `reason=validated_grant`; anything else — `no_tools`, `failed`, a spawn
that never completes — falls through to the ordinary fresh-mint spawn loop
below rather than returning early. That fallthrough is deliberate: the
validation spawn already proved the existing pair does not answer, so the next
thing Connect should do is exactly what a user clicking it expects — open a
real consent page — rather than surface a coarse error for a mint the button
was never asked to abandon.

**This validation is a mint-time decision, never a poll-time one.** The
30-second status poll (`collect_connection_statuses`) still answers from the
cheap artifact stat alone, because that badge only has to be *eventually*
honest and a per-poll authenticated spawn would turn an idle dashboard tab into
a standing cost with no click behind it. Validation runs exactly once, at the
moment a Connect or Reconnect click asks the mint to decide whether a URL is
needed — the one place the cost is bounded by a real user action and the one
place the answer changes what the click actually does.

**A failed check keeps a `needs_auth` card off Connected for the page visit.**
When the check fails and the fresh mint then gets no challenge, the mint ends
`failed` with `reason=mint_grant_unproven`. The poll still reports
`grantPresent` from the artifact stat, and beside the tokenless probe's
`needs_auth` that would fold to Connected. So the Connections page remembers
the slug for the visit and treats that grant as unconfirmed: the card shows
`not-verified`, its status word is `signin` (`connectionsPageView.idleWord`), and the
`mint_failure_grant_unproven` reason line shows; once that line is gone the
`sign_in_stopped` fact (the saved sign-in no longer works) stands in place of the
indeterminate hedge. The attempt's chat-banner fence stays
too: a banner from before the attempt cannot say Connected or Waiting, unless it
completes only after the failure (a new consent in chat). Only proof ends the
fence, in one of three ways: this tab's own later mint reports `granted` without
`not_saved`; a chat consent completes after the failure; or a status answer whose read
started after the failure carries `mintGranted` (the provider's mint row is `granted`,
has no `not_saved` mark and is not an unclaimed premint). The status feed is the record every tab
shares, so a Connect that ends `granted` in another tab, a chat Connect card or
a KAS sign-in ends the fence in this tab too. The page numbers its status reads
and records the count when it sets the fence, because a cached or older answer
can carry a `mintGranted` from before the failure; an answer the page rewrote
itself has no read number and proves nothing. The number is kept beside the
answer the query hands back, through the status query's own structural-sharing
function, since that object is often not the one the fetch returned. When the fence ends this way the
card reads as if there had been no fence (no forced `not-verified`, no
`sign_in_stopped` line, no grant hedge), and the attempt's failure line goes
too while it is still the card's line. An answer that only stops reporting
`mintFailure` is no proof: a Cancel of a later Connect, an OAuth app change or a
gateway restart removes the failed row while the disproved files stay on disk.
A sign-in outside any Connect (kiro-cli) writes no mint row, so that card stays
`not-verified` until a later Connect succeeds or the page reloads. A
reload or a remount forgets the fence, and the card is back on the artifact
verdict: the known limit above.

### Boot path

Both handlers import the mint engine and the status module **function-locally**.
The gateway imports the dashboard handlers package at boot, and the mint engine
drags in the ACP client, the credential predicate and the PID registry;
`test_the_handlers_package_does_not_import_the_mint_engine` enforces that in a
subprocess, so hoisting either import to module scope turns the suite red.
`test_no_boot_path_module_loads_any_warm_or_mint_module` probes the same boot imports by
module prefix, so a `warm_runtime` owner reached without its facade is caught too.

## Minting and the warm table

Cold mint (`kiro_crew.connections.mint`) spawns one kiro-cli process per provider for one
approval URL: ~7.5s per card. `kiro_crew.connections.warm` serves the whole gallery from one
process, and every rule below answers an observed failure.

**Placement.** `src/kiro_crew/connections/warm.py` is the warm engine's one import and patch
surface, and it composes eight private owners under `kiro_crew.connections.warm_runtime`; the
dashboard handler adds only endpoint wiring -- `expire_dead_mints` on the status path,
`_audited_mintable_providers` plus `warm_mint_all` on the premint path, and `adopt_shared_mint`
on the mint path. The dashboard server registers two lifecycle hooks in both full and headless
modes: a tracked startup task that scavenges dead private generations off-loop without delaying
the listener bind, and a cleanup hook that retires the live runtime. Those hooks import the warm
module lazily, so importing the server alone still does not construct or spawn the engine, and
no boot-path module loads a `warm_runtime` owner either.

| Owner | Holds | Why there |
|---|---|---|
| `src/kiro_crew/connections/warm_runtime/spec_plan.py` | `_WarmSpecPlan`; the reuse rules `_plan_is_servable` and `_resident_roster_is_asked_for`; per-provider entry derivation (`_registry_server_entry`, `_operator_oauth_client`, `_auth_shape`, `_warm_mintable_entry`); `_wanted_aliases` | rules over registry and configured entries; `_operator_oauth_client` reads config, env and the vault on every call, so callers reach it only from sync helpers behind `asyncio.to_thread` |
| `src/kiro_crew/connections/warm_runtime/start_identity.py` | `_process_identity_live` and the start-identity helpers it compares with | the tri-state PID-reuse verdict both generation readers act on |
| `src/kiro_crew/connections/warm_runtime/shared_rows.py` | the two-axis predicates (`_warm_table_row`, the counts built on it, `_mint_is_cold_held`, `_mint_is_adopted`); the atomic `_claim_shared_mints`, `_dispose_displaced_rows` and `_release_shared_claims` (shielded whole: it takes every row out of the table with no await, then disposes outside the lock, so a second cancel during a rollback strands no `minting` row) | one claim transaction over the cold engine's table, bound from `mint` exactly as the facade binds it |
| `src/kiro_crew/connections/warm_runtime/spec_body.py` | the fixed warm names (`_WARM_AGENT_PREFIX`, `_WARM_NAME_RE`, `_WARM_BASE_AGENT`, `_WARM_ALL_AGENT`) and `_WARM_SPEC_SENTINEL`; the sentinel-first body (`_warm_spec_description`, `_warm_spec_body`) with `connections_tool_aliases`; the stale-name predicate `_is_stale_warm_spec` and the ownership marks `_warm_ownership_marks` | the text a plan writes and the ownership judge compares; the judge and its private-scope reader stay in the facade as link-screen sites, and the gated writer stays beside them as a seam tests substitute |
| `src/kiro_crew/connections/warm_runtime/generation_tree.py` | the generation root and its marker constants; the owner-marker writer (`_warm_generation_owner`, `_write_warm_generation_owner`); `_create_warm_generation_dir`, `_bind_warm_generation` and `_remove_warm_generation_dir`; the proven release (`_spawn_left_no_process`, `_release_runtime_generation`) | one directory's lifetime; the marker reader, the plain-directory screen, the death verdict and the boot scavenger stay in the facade |
| `src/kiro_crew/connections/warm_runtime/mint_process.py` | `_acp_runtime_factory`, `_warm_session_mcp_servers` and `_runtime_alive`; the `_WarmSession` and `_WarmMintResult` records; `_collect_oauth_requests`; the reporting teardown `_destroy_session_quietly` and `_kill_quietly` | the primitives `_WarmMintRuntime` calls; the timeouts and drain bounds stay in the facade's tunables, some of which tests substitute |
| `src/kiro_crew/connections/warm_runtime/rearms.py` | `_rearm_dead_warm_mint`; the per-provider invalidation re-arms (`rearm_invalidated_provider`, `_rearm_invalidated_provider`, the `_invalidation_rearms` registry, `_forget_invalidation_rearm`) and their teardown `_settle_invalidation_rearms` | automatic replacement, which re-enters the ordinary scan and `warm_mint_all` |
| `src/kiro_crew/connections/warm_runtime/table_flow.py` | `warm_mint_all`; `_absorb_warm_requests`; the handoff (`adopt_shared_mint`, `_adopt_shared_row`); late-frame recovery (`_recover_redrained_requests`, `_providers_with_requests`) | the premint and mint request paths over the table |
| `src/kiro_crew/connections/warm.py` | the public API; every patch seam and tunable; the provider scan; `_warm_spec_plan`; spec ownership (judge, private-scope reader, gated writer); the generation marker reader, plain-directory screen, death verdict and boot scavenger; `_WarmMintRuntime` and its singleton; `_warm_row_alive`, expiry, `_warm_activate`, the drain and the reaper; `_credential_bearing_slugs` | pinned to the file by the link-screen baseline, the agent-spec call-site ratchet, the session-registry gate, the security spec's citation of `warm._credential_bearing_slugs` and the composition contract's pinned-construct list (the death verdict and the boot scavenger), or the runtime and the seams the owners call into |

`warm.py` re-exports every owner name as the same object, and no owner imports the facade,
`kiro_crew.acp` or `kiro_crew.providers` at module scope. An owner reads every name the facade
defines, and every name a test or caller substitutes on it, through `_warm_facade()` at call
time and never by its bare name: `shared_rows` disposes a row through `warm._dispose_mint`,
and the other owners reach the runtime singleton, the tunables, the generation screens and
the request-path seams the same way. `test/test_connections_warm_mint_composition_contract.py`
pins the first three properties and the facade names each owner calls;
`test/test_warm_runtime_patch_reach.py` pins the rest of the fourth, deriving the substituted
names from the test trees' own patch targets and refusing a bare read of one in any owner.
The cold engine stays whole in `mint.py`: every rule there either reads the
module-level table and seams its callers substitute on `mint`, or is held in the file by the
agent-spec call-site ratchet and the agent-SDK boundary baseline, so an owner split out of it
would only forward. Its KAS route is the one sibling, `mint_kas.py` (below), which reads the
table and every seam through `mint` at call time for the same reason.

### While chats run on KAS, the sign-in runs on the KAS engine

A KAS chat reads a remote server's tokens from Crew's gateway-wide grant vault
(`<data_home>/kas/mcp-grants/.vault`, served over `_kiro/secret/*`; see
[acp-client](acp-client.md#kas-mcp-oauth-sign-in)), never from kiro-cli's cache. A kiro-cli
mint therefore left Settings > MCP > Sign in and the Connections card signed in for Kiro CLI
chats only, while every KAS chat reported the server `failedAuthorization` with no tools.
So `start_oauth_mint` first asks `mint_kas.kas_connect_entry`, and when it answers, the whole
sign-in runs in `mint_kas.mint_on_kas` instead, on the same row, token, holdings and release.

**When.** Ordinary chats run on KAS (`status.chat_backend_is_kas`) and the server's entry is one
the engine is sent as its bare url: no `oauth` block, no `headers`, an ASCII url, and not a
pre-registered registry provider (`mint_kas.kas_connect_entry`), whether
`agent.kas_persist_mcp_sign_in` is on or off. A pre-registered provider signs in with the
operator's client, which only kiro-cli reads, so it keeps the kiro-cli mint and its warm premint;
so does every sign-in on another backend. The same rule decides the Connect handler's
warm-adoption skip and the premint filter (`mint_kas.kiro_cli_sign_in_providers`).
`mint_kas.kas_sign_in_entry` is that rule AND persistence on (`mcp_grant_kas.persistence_enabled`,
fail-closed): a Connect that leaves the sign-in where a KAS chat reads it. Its readers keep that
meaning: the chat's `card_owned` tag (`chat_turn/mcp_session._card_owns_sign_in`, so with
persistence off a KAS chat keeps its own Authorize card), the Test refusal, the card's
`crewHeld` and the MCP row's `kasChatSignIn` (`kas_sign_in_routes`).

**Saved or not.** `mint_on_kas` reads `persistence_enabled` once per flow. On, the flow below
runs as written. Off, the engine's handshake declares no secret storage, so the engine keeps
the sign-in in its own memory and the sign-in dies with the mint's process: the flow never
reads the vault (no saved-tokens lookup, so a `failed` first report is `mint_server_failed`), and
writes, removes and changes nothing in it; a grant saved while the setting was on stays exactly
as it was ([decision](../../decisions/2026-11-03-kas-sign-ins-stay-stored-when-the-setting-is-off.md); this route: [decision](../../decisions/2026-12-20-with-mcp-sign-ins-not-saved-connect-signs-in-on-kiro-crews-own-engine.md)). The watcher's proof is the session reporting the server
`ready` after the sign-in began, and the `granted` row carries `not_saved: true`, which the
mint-state answer serves; a row granted at once, with no consent URL, carries no mark. The
start's SEL line adds `saved=False`. The Connections card shows one `warning` line for a
`granted` row with the mark ("Nothing was connected: MCP sign-ins are not saved. Chats ask you
to sign in when they need it."), since the card's verdict reads only a stored grant and
stays on Connect. A tab that reloaded during that Connect has no mint poll of its own, so it
shows the same line from the status feed's `mintNotSaved` (sent instead of `mintGranted`) once
the feed stops reporting the mint in flight. A sign-in nothing saved proves no stored grant, so
neither ends a failed check's fence. The chat's Connect card (`connection.connect`) keeps
the mark in its poll evidence and fails with the code `mint_sign_in_not_saved` ("signed in, but
the sign-in was not saved") instead of ending applied, since the account did not connect. The
card shows the Connections card's line through its generic error notice, with Dismiss and no
Try again, since another press saves nothing either, and no Ask the agent. The MCP Servers
row's Sign in shows the same warning line after such a sign-in and returns to Sign in.

**How.** The one-server mint spec is written exactly as for kiro-cli
(`_write_mint_agent_spec` with the entry pinned), and a KAS engine process starts on it
through the session manager's runtime accessor, with an explicit empty `mcp_servers` array so
the session mounts that server and nothing pooled. Its handshake declares Crew's secret
storage (`runtime_spawn_launch._with_mcp_sign_in_storage`), so what the engine stores lands in
the vault. The session's MCP report places the server:

| Report | Row |
|---|---|
| `ready` at once | `granted`, no URL: the vault already holds a working sign-in, or the server needs none |
| `failed`, no saved tokens for the url | `failed`, `mint_server_failed` |
| `failed`, saved tokens for the url | as `awaiting_auth`: the engine keeps tokens whose refresh the vendor refused with an error other than `invalid_grant` / `invalid_client` / `unauthorized_client`, reports the server failed and asks for no sign-in, so Connect replaces them (the `startOAuth` reset drops every credential first) |
| no state yet (none of `ready`, `awaiting_auth`, `failed`), saved tokens for the url, after `_SAVED_SIGN_IN_SETTLE_SECONDS` (20 s, never past `_MINT_READY_TIMEOUT_SECONDS`) | as when the token endpoint holds the saved sign-in's refresh, which keeps the server connecting until its 300 s `timeout`, past the row's 60 s wait for a link, and a `startOAuth` reset sent meanwhile joins that connect and opens no URL. A server that reports `ready`, `failed` or `awaiting_auth` within 20 s takes the row for that state instead. A second process signs in while the first is kept until it reports a state or `_MINT_READY_TIMEOUT_SECONDS` from its start passes, its stores and deletes from then on landing only while the vault entry is the one it last read or wrote (`kas_secret_storage.SecretStorageServer.write_over_seen_only`, through `McpGrantStore.store_if_revision` / `SecretVault.set_if_revision_sync`), so a refresh it sent and the token endpoint answers within that deadline is saved, and one answered after a sign-in the second process completed is dropped. The saved sign-in is not removed: the second process keeps the url's sign-in entries apart from the vault (`kas_secret_storage.SecretStorageServer.keep_apart` on `mcp_grant_kas.kas_saved_sign_in_names`: `tokens`, `kiro-path-tokens` and both client registrations), set after the spawn and before the session mounts the server, so it reads none and the server reports `awaiting_auth`, and its `startOAuth` reset deletes none of the vault's. It never releases that hold (`release_apart`): the hold goes with the process. Its completed sign-in, the first store of a tokens entry, is written to the vault in one write with the client registration it holds, replacing those entries only then (an entry it does not store again stays); the row turns `granted` only once the session also reports the server connected, whatever the vault held as it began, since this process read none of it. Until then every KAS chat keeps reading the saved sign-in, so a slow `initialize` on tokens that still work still connects there. A sign-in the person abandons or that fails leaves the saved sign-in as it was. A second process spawned with no secret server (sign-in saving turned off since the row started) cannot keep them apart and its sign-in would not be saved, so the row is `mint_server_failed` before its session opens. A second process that reports `failed` goes on to the sign-in like a failed start with saved tokens, whether or not the vault still holds them (the first process's refused refresh may have cleared them), so a server that needs consent opens its link, and a retry after a rejected URL starts kept apart too. A row cancelled or replaced by a newer Connect by then shows no link: its process is released, and the mint is logged as `superseded`, or with the process's own failure when that comes first |
| `awaiting_auth` | the engine is sent `_kiro/mcp/resetServer` with `startOAuth`; the consent URL it opens as `_kiro/openExternalUrl` runs the same discovery step and credential gate (one fresh process before `mint_url_rejected` is final) and the row turns `waiting` |

The process and its PID claim are held while the user consents, because the engine's callback
listener and PKCE verifier live in it. With the sign-in saved, the watcher marks the row
`granted` once the vault holds the server's `kiro.mcp.<hash>.tokens` entry from this sign-in: its appearing is the proof when
none was there as the sign-in began, and with stale tokens already there the session must also
report the server connected. The vault key is the MOUNTED entry's own `url` (a trailing slash
makes a distinct key), not the registry url the start was asked with. The engine ends a sign-in with its connect attempt (the server's
`timeout`, 300 s for a remote entry with none; see [acp-client](acp-client.md#kas-mcp-oauth-sign-in)),
and with it the listener. It answers the reset at most 60 s in, while the attempt may still
run, and the consent URL's own frame keeps the server `awaiting_auth`, so the watcher reads an
answered sign-in as ended only once the report has the server `failed` (a timed-out or denied
attempt). The report's `failures` text tells the two apart: the engine writes
`OAuth authorization failed: …` only when its callback received an authorization error, so that
end is `failed` / `mint_sign_in_rejected`, as for the kiro-cli mint. Any other such sign-in
without saved tokens is `expired` rather than left showing a URL
nothing can redeem. An attempt that ends with no `failed` report (stale tokens and a 401 after
consent, or a reset the engine skips) waits for the TTL, which bounds the rest; a new Connect
replaces the row. That expiry
carries no reason, so the card reads it as the sign-in window running out ("Sign-in timed
out"), as for the kiro-cli mint. How the start ends (a URL published, granted at once, refused
or failed) is audited on the mint's own SEL line with `route=kas`; the watcher's later
outcome is logged, as the kiro-cli watcher's is.

**The MCP Servers row.** Every MCP list the table reads (`/api/mcp/servers`, `/api/mcp/probe`
and its cached form) stamps `kasChatSignIn` on a row that asked for OAuth, while chats run on
KAS and Crew does not hold the sign-in (`mcp_probe._annotate_kas_chat_sign_in`). `chat`: the
row's Sign in is not saved where a KAS chat reads it (`mint_kas.kas_sign_in_routes`, the saved
rule above over one read of the main spec: persistence off, where it runs on the KAS engine
and stays in memory, a pre-registered provider, an entry the engine is not sent bare, where it
runs on kiro-cli), so the row says a KAS chat signs in from the chat. `again`: the row's Sign in runs on
the KAS engine, but the grant the row reads as Signed in is one the KAS vault does not hold
(a kiro-cli mint wrote it), so the row says to sign in again. Any other row has no key and no
line.

**The Kiro CLI harness's sign-ins are copied once.** On an install that used Kiro CLI
(`kiro_cli_install.install_used_kiro_cli`: a saved `"kiro"` harness choice or Bot pin,
remembered in `<data_home>/kas/used-kiro-cli` at the first gateway start),
`mcp_grant_import.copy_kiro_cli_sign_ins` runs post-bind on a worker thread
(`maintenance._kick_kiro_cli_carry_over`, both entrypoints). kiro-cli names each pair only
by a hash of the server's url, so the servers come from Kiro Crew's configuration
(`mcp_grant_import._servers`): the main spec (`mint_kas.kas_sign_in_servers`), the mcp.json
files a KAS chat reads outside any workspace (`kas_settings_mcp.settings_file_servers`:
Crew's global file and the one under `KIRO_HOME`), and every agent spec in the agents
directory (`agent_discovery.iter_declared_specs`). A server only a workspace's mcp.json
names is not copied: no workspace is known at gateway start. The whole pass, from listing
the servers to the last vault write, holds the MCP config lock a Disconnect holds
(`_get_mcp_lock_sync`), so a server disconnected during a start is purged and its pair
unlinked either before the pass lists it or after the pass wrote its entries, which the
Disconnect then removes; a lock that cannot be taken leaves the pass for the next start. A
url whose kiro-cli cache key cannot be derived (a port that is not a number) is skipped by
name, and the other servers are still copied. For each of those servers whose sign-in
is saved for KAS chats by the rule above (`mint_kas.kas_sign_in_urls`, the same predicate as
`kas_sign_in_routes`), when the vault holds none of the server's saved sign-in entries, it
reads kiro-cli's v2 pair (`mcp_grant.grant_artifact_paths`) without following a
link, at most 64 KiB each, as a JSON object, and writes the engine's `client` and `tokens`
entries in one vault write (`SecretVault.set_many_if_absent_sync`, which checks the names
again under the store lock, so a sign-in the engine saved meanwhile wins). `created_at` is
each file's mtime, and `expires_at` the token file's mtime plus its `expires_in`. An expired
token with no refresh token, a token without `access_token`/`token_type` and a registration
without `client_id` are not copied. Each file read is an SEL audit-only read event
(`mcp_grant_import.kiro_cli_sign_in`), fail-closed on `success`; kiro-cli's files are never
changed, its 3.x `~/.kiro/secrets.json` is never read, and the log names servers and a count
only. A pass that cannot finish (chats not on KAS, persistence off, nothing configured, an
mcp.json, the agents directory, the vault or a file unreadable, an audit not recorded)
records nothing; a finished one creates
`<data_home>/kas/copied-kiro-cli-mcp-sign-ins` and the copy never runs again. A copied row
then reads as signed in on the vault, so it carries no `again`. Decision: `2026-12-19-kiro-crew-copies-the-mcp-sign-ins-the-kiro-cli-harness-kept.md` in
`docs/decisions/`.

The same lists stamp `harnessSignInUnused` (`mcp_probe._annotate_harness_sign_in`) on the
same rows (OAuth asked, Crew does not hold the sign-in) while `agent.acp_backend` names a
backend whose capability record does not honour remote MCP OAuth
(`honors_remote_mcp_oauth`) and that is not KAS. The row's Sign in runs on kiro-cli there,
and neither kiro-cli's cache nor the KAS vault is read by such a chat. The value is
`{backend, crewSignIn}`: `backend` is the chat backend's id, which the row names by its
display name; `crewSignIn` is true when that backend is in `ACP_BACKENDS_CREW_OAUTH_BRIDGE`,
the bridge serves the row's entry, and this build lets feature previews change
(`edition_locks.local_enable_locked`). The row
shows one line beside its sign-in control, in the sign-in-required and signed-in states
alike: chats on that harness do not use this sign-in, plus, for `crewSignIn`, that turning
on MCP sign-in by Kiro Crew gives them one that works and the "Open Kiro Crew sign-in
setting" link to the highlighted switch. It never says the chat has no tools: a sign-in made
in the harness itself may work. With the preview on, a bridged backend stamps no value on a
row whose entry the bridge serves until that row reads signed in (its Sign in then runs
through Kiro Crew), and a row that reads signed in from a grant Kiro Crew does not hold
(`authGrantPresent` true, for example a sign-in made on kiro-cli before the preview was on)
gets `crewSignIn` false, so the line says those chats do not use that sign-in and never
offers a switch that is already on. An entry the bridge
does not serve (`crew_oauth.bridge_serves_entry`, `routed_slug`'s per-entry checks without
the preview or a held grant: for example an owner-added legacy SSE server, whose `type` is
`sse`, one that sends its own credential header, `crew_oauth.has_credential_header`, one a
Connections card claims under another name, or one under a name an owner-added sign-in
cannot carry, `owner_servers.is_signable_name`) always gets `crewSignIn` false and keeps its
line with the preview on, because any Sign in it offers still runs on kiro-cli. Kiro CLI and
KAS chat backends and an unreadable config stamp none.

The table's probe carries no token, so a server whose saved sign-in stopped working answers
it with its challenge and reads the same as a working one: Signed in, no tools listed. A row
the owner added from the page (`ownerSignIn`) offers Sign in again there, which replaces
tokens the engine could not refresh (the report table above); one whose sign-in Crew holds
(`authCrewHeld`) does not, unless Crew's proxy found the provider refusing that grant
(`authGrantRefused`, [mcp](../../architecture/mcp.md)): that row reads Sign in needed and
offers Sign in again, whose fresh pair replaces the refused one, also when the server answered
the anonymous handshake (Online), or failed the anonymous check for any reason (Error), and
also with `connections_ui` off. The provider's card under Settings → Connections reads the same record: a refused Crew-held
grant is Needs attention with Reconnect, never Connected (`connectionStateFor`), whether the
proxy or an app's Connection call found it refused. Recording a refusal
(`connect_card_raise.mark_dead_grant`), and a renewal, sign-in or Disconnect that ends one
(`settle_dead_grant`), pushes the `mcp_servers` refresh, so an open page shows it without a
reload; a repeated refusal of the same grant pushes none. Only the revision the refused request carried is marked, so a
grant the owner stored while that request was in flight never reads as refused, unless the
provider's token endpoint rejected that newer grant's refresh token on the retry.

**A renewal ends without its caller.** `crew_oauth.usable_grant` is the one renewal path, for
chat's proxy and for app calls. A caller may leave while it waits for the lock, and then no
renewal starts. Once one runs it is its own task (`renewal_tasks.run_to_end`): it holds the
lock through the vault write and marks or clears the card itself, because the provider spends
a single-use refresh token when it answers. `disconnect` runs the same way, and it too writes a
missing grant id before it renews or revokes, so a reader that writes one meanwhile cannot move
the revision it works from: the pair it revokes is the live one. The gateway's exit closes admission
as its graceful stop starts (`close_renewals`) and waits for what is running beside that stop
(`drain_renewals`), at most 9 seconds from its start; a planned
restart waits at most as long, once, just before it replaces the process
(`pre_exec_stops.drain_queued_writes`). Both close admission before they look at what is
running: a renewal or a Disconnect that comes later is refused before it asks the provider
(`gateway_restarting`: an app reads `connection_unreachable`, chat reads that Kiro Crew
is stopping or restarting), and
`pre_exec_stops.restart_called_off` opens admission again when the restart does not happen,
unless an exit closed it too. `needs_auth` means the grant is absent or refused, or the client
registration it was issued to is gone, nothing else: `grant_unreadable` is a vault or an entry
that did not open, `renewal_failed` a failed vault write, and a token endpoint's 5xx, 407, 408
or 429 keeps its status as the code (`token_error`), whatever error its body names. The proxy
tells the harness to try again for each of these.

A row with a held grant that
the page cannot sign in to (added any other way, so the gateway refuses its mint) says in
words instead of showing nothing: it is signed in, this page cannot list its tools, a tool
call in chat is the real check, and if a tool fails a chat message naming the server signs
in. The line is shown on a working server too, so it names no reinstall. The
chat's `mcp_sign_in_needed` notice names only the chat way in, never this page
([acp-client](acp-client.md#kas-mcp-oauth-sign-in)).

**The handler side.** `api_connections_mint` skips warm adoption for a provider whose Connect
signs in on KAS: a warm URL was minted by kiro-cli, so adopting it would write the grant back
into kiro-cli's cache. It asks the rule above (`kas_connect_entry`, through
`_connect_signs_in_on_kas`, saved or not) after the card has written the entry, so a Connect the mint keeps on kiro-cli still adopts its
warm URL. The premint asks before the click, so it and both automatic re-arms warm only
providers whose Connect would still sign in on kiro-cli (`kiro_cli_sign_in_providers`): a
pre-registered provider, or one whose main-spec entry the engine is not sent bare. A provider
the spec does not hold yet is judged by the bare registry url its Connect writes first. Test
enumerates through kiro-cli's grant, so the card offers none for a provider whose Connect saves
its sign-in for KAS chats (`crewHeld`) and `api_connections_test` refuses it with 409
`kas_sign_in_test_unsupported` (`_signs_in_on_kas`, which reads `kas_sign_in_entry`).

### The handoff: how a premint reaches the click it was minted for

The table and the per-caller Connect flow share a row store and nothing else. Reading `shared`
as if it answered both *who owns this row* and *what judges its liveness* makes three defects
reachable, so the row keeps the two axes apart:

| axis | mark | meaning |
|---|---|---|
| OWNERSHIP | `shared` | nobody has claimed this URL; any Connect may adopt it |
| PROVENANCE | `generation` / `activation` | the verifier is in the shared process, so `_warm_row_alive` judges redeemability |

`adopt_shared_mint` clears the first and keeps the second. Each defect follows from reading
one axis where the other was meant:

- **The click threw the answer away.** `api_connections_mint` called `reserve_mint_row`
  unconditionally, and that pops WHATEVER row is at the slug, so `start_oauth_mint` disposed
  the URL the premint had just minted and then paid a ~7.5s cold spawn to replace it. Adoption
  now runs FIRST; a refusal falls through to the cold path, which stays correct and stays the
  only path for a provider warming never covered. Adoption is atomic by construction -- every
  step between the read and the last write is synchronous -- so two clicks racing one row
  serialize on `_mints_lock` and the loser simply finds `shared` already cleared. The token is
  rotated, which is what fences the adopting tab against both the premint's own rollback and a
  sibling tab; **the watcher must be re-armed in the same synchronous run**, because every
  write in `_mint_watcher` is guarded on the token it was started with, so rotating alone would
  leave the row watched by a task that can no longer touch it -- nothing to flip it `granted`,
  nothing to expire it, and the shared process resident for good.
- **One premint flipped every card.** `_classify` read any `minting`/`waiting` row as
  `awaiting_consent`, and the page's `waitingSlugs` memo folds those slugs into its waiting
  set -- so warming presented every mintable card as mid-consent with no user action. An
  unclaimed row now falls THROUGH to the grant branches: the honest verdict for a URL nobody
  asked for is the one the card would get with no row at all, and a fourth status would be one
  the frontend has no rendering for. The seam is a `shared` flag on `pending_mint_for`'s view
  rather than that view hiding the row, because ONE view feeds two readers with opposite
  needs: the classifier must refuse it as consent, while the mint-state poll must still tell
  it from `idle`, which its own contract defines as "no mint exists for the provider" -- the
  lie a filtering view would tell on exactly the slug a card has just adopted.
- **The poll destroyed what it went looking for.** `_mint_holder_alive` reads the row's own
  `client`, which a warm row never owns, so it answered False -- and False there is a VERDICT,
  not a shrug, because `expire_dead_holder` acts on it. The first mint-state poll on a warm
  slug therefore withdrew a URL whose process and session were both alive. The cold judge now
  ABSTAINS on any row carrying a `generation`, which makes `expire_dead_mints` the only reader
  that can withdraw one -- it is also the only reader that can see the registry those stamps
  name.

Because adoption clears `shared`, every warm-side predicate had to move onto `_warm_table_row`
(`shared` OR `generation`) rather than `shared` alone, and both disjuncts are load-bearing:
`shared` is the only mark a row still `minting` carries -- precisely the row a cancelled
activation must not leave behind -- while `generation` is what an adopted row still has. Five
readers depend on it, and an ownership-only test breaks each differently: `_live_row_count` and
`_shared_mints_pending` stop keeping the adopted row's process parked, so **the reaper retires
the process holding the URL the user is part-way through redeeming**; `_activations_in_use`
lets the sweep destroy the session answering its redirect; and `_expire_shared_mints` plus
`expire_dead_mints` stop withdrawing it when its holder dies, leaving a card serving a URL
nothing can complete. `_claim_shared_mints` needed the mirror-image guard: `_mint_is_cold_held`
cannot see an adopted row either -- it owns no `client` -- so a later premint sweep displaced a
URL a user was mid-consent on. `_mint_is_adopted` is that guard.

**The premint request path.** `POST /api/connections/premint` is fired once on mount by the
Connections page (`premintFiredRef` in `ConnectionsPage.tsx`). The endpoint adds a handler, not
a rule: it scans the mintable candidates off the loop, hands that same list to `warm_mint_all`
so the slugs it reports and the rows the engine claims come from ONE registry read, and answers
without awaiting the activation — warming costs seconds, and a card's verdict is its own mint
state rather than this list. Proactive refresh attaches to the reaper (`_warm_mint_reaper`) when
its dependent slice lands.

**One automatic replacement, single-flight, disarmed by shutdown.** Resilience is owned by the
same reaper that detects process death. An explicit page warm arms ONE automatic replacement
(`arm_supervision`, `_WARM_REARM_ATTEMPTS = 1`). A dead generation reserves one single-flight
re-arm task that reuses the ordinary tri-state candidate scan, the premint's KAS sign-in filter
and `warm_mint_all` without granting itself another attempt, so a second death cannot form a
restart loop; a present grant and an unreadable grant cache are both skipped by that scan.
Concurrent observers share the one task rather than each starting their own. Deliberate shutdown
disarms recovery, settles the in-flight task, then retires the process. No provider-level recovery
state crosses the API.

**Parked generations are drained, not leaked.** `sweep_retiring` is the only thing that retires
a parked process, and every route to it runs off a new mint — so `_drain_parked_generations`
keeps sweeping until `parked_count` reaches zero, and both routes run it. Without that a parked
process, alive only for a card still mid-consent, would outlive the gateway that spawned it.

**A planned spec is verified twice, because a spec is activated BY NAME.** The writer refuses a
path whose contents this module did not write, which protects the FILE; `_unowned_plan_specs`
then re-verifies off the loop that every planned spec exists *and* is sentinel-owned BEFORE the
runtime is constructed, which protects the SPAWN. The runtime is handed `agent=<fixed name>` and
kiro-cli resolves that name from the project-local agents directory, so without the second check
a refusal would hand kiro-cli a stranger's spec at that name and initialize its `mcpServers`. A
refusal aborts warming entirely and is audited; the cold path still serves every Connect.

**Row identity is an opaque token, never a timestamp.** Claiming returns `{slug: token}` and
both absorb and release verify that per-row token (`_new_mint_token`). `started` is information,
never a fence: it is a `time.monotonic()` reading, and that clock has ~15.6 ms granularity on
Windows, so two Connects for one provider inside a single tick read as the same row and every
token guard keyed on it would fail open. The token is deliberately neither a clock reading nor a
counter — a counter restarts at the same value with the gateway, letting a tab holding a
pre-restart token match a post-restart row.

### Specs are read once at spawn

A spec written after spawn is invisible (`set_mode` answers "Mode not found") and a rewrite is
not honoured, so the whole set is written before spawn and any change needs a *new process*,
tracked by `_WarmSpecPlan.digest`. A respawn destroys every peer's in-flight consent listener,
so respawn frequency is the dominant design pressure:

- **The spec universe is registry-derived and blind to grant and cancel state.** Connect writes
  an MCP entry for the provider being connected, so a config-derived plan changed on every
  click, and a plan tracking "who needs a URL now" changed on every completed consent and every
  Cancel -- either retired a process holding other cards' listeners.
- **Digest equality is not the respawn test** -- it reads a set that *shrank* as one that
  changed. `_plan_is_servable` asks whether every entry the new plan needs is already resident
  with an identical authorization ask, re-activating on the same process when it is: a Connect
  costing 0.13s instead of 7.5s. An unservable change **parks** rather than kills, so the
  outgoing generation keeps serving the consents it holds until the reaper collects it, once
  its rows are gone or expired.

### Tool-alias key shape

`resolve_tool_aliases` de-collides by registry **slug**, keying `@slug/tool`, while a warm spec
mounts under `mcp_server_alias(slug)`. Where the two differ a slug-keyed entry names a server
the spec never mounted, kiro-cli applies no rename, and the collision returns silently, so
`connections_tool_aliases` re-points keys at the mounted alias and leaves the resolver
authoritative over which tools collide. Every registry slug is slash-free today, so this is an
identity map holding the shape contract of the spec we write, not a live defect. **Every**
claimant is renamed and none keeps the bare name, so a slug-collision test must assert that rule
rather than a keep-the-first-claimant one.

### Filesystem work never runs on the loop

Every flow reads the user's config, a private generation tree, the old global agents directory,
or kiro-cli's OAuth cache, any of which can sit on a network mount where a stat is unbounded, so
all of that work lives in SYNCHRONOUS helpers and a coroutine reaches them through
`asyncio.to_thread` -- enforced by a fixed-point drift guard in `test/test_connections_warm_off_loop.py`
that reuses the mint engine's own primitive sets so the two cannot drift apart. It reads
`warm.py` and every `warm_runtime` owner as one call graph, so a coroutine that moves into an
owner still owes the invariant and a helper the facade re-exports still counts. What the guard
pins today is the exact set of helpers doing filesystem work, so the lifecycle slice can neither
call one from a coroutine nor quietly drop the filesystem work the guard's coverage rests on
without failing it.

### Session-handle ownership, made explicit

An implicit handle transfer — a handle moving between "the backend has it", "we have it" and
"the registry has it" with no stated rule about who is responsible when an await in between is
interrupted — is the defect this table exists to prevent. The rule is one sentence: **a handle is
registered before anything can interrupt, and forgotten only once its destroy has completed.**
Every touchpoint:

| # | Point | Transfer | How it is cancellation-safe |
|---|---|---|---|
| 1 | `runtime.create_session` in `_activate_locked` | backend → us | Run as a SHIELDED task we keep a reference to, so the handle stays reachable when the wait is abandoned. `except BaseException` → `_abandon_session_creation_locked` → re-raise. |
| 2 | `_sessions[activation] = _WarmSession(...)` | us → registry | No await between the handle arriving and the registration (counter bump + dataclass are sync). Atomic by construction. |
| 3 | abandoned create, handle recovered | backend → registry | Registered settled-and-expired *before* the destroy, so it enters rule 6 rather than being a special case. |
| 4 | abandoned create, no handle recovered | — | `create.cancel()`, then the generation is **quarantined** (`_plan`/`_digest` cleared) so the next activation stands it down and the orphan dies with the process. See the bound below. |
| 5 | oauth-poll failure in `_activate_locked` | registry → destroyed | Record marked settled + `expires_at = 0` BEFORE the destroy, popped after. An interrupted destroy leaves a sweepable record. |
| 6 | `_sweep_sessions_locked` | registry → destroyed | `try/finally` popping only when `destroyed` is true. Held across the await on purpose: a lock-free reader then over-reports liveness briefly, which keeps a row waiting rather than withdrawing a URL. |
| 7 | `_drop_generation_sessions` | registry → dropped, no destroy | Sync, and correct: the process is dead, so its sessions died with it. |
| 8 | `_retire_locked`'s `_sessions.clear()` | registry → dropped, no destroy | Sync. Every runtime is being killed, so every session dies with its process; on this path withdrawing the rows is the intent. |
| 9 | `_destroy_session_quietly` | — | Swallows `Exception`, propagates `CancelledError` **by design** — that is what lets callers 5, 6 and 3 retain the record and retry. |

Two awaits in `_activate_locked`'s own `except BaseException` handler are the cleanup rather
than a window, and their safety is state ordering (rule 5) rather than a nested handler, so
they are pinned by behavioural tests instead of the AST guard.

That guard is now bound to **specific (function, await-target) pairs**, not to "this function
contains some protected try" — the coarse form is what let a bare sibling await in
`_activate_locked` pass by association, and it omitted `_sweep_sessions_locked` entirely.

**The residual, and its bound.** A `session/new` the backend accepts *after* we cancel the
create carries no id we hold, so nothing can address it directly. Retirement of the runtime does
not bound it: any card holding a URL keeps `_shared_mints_pending` true, which resets the
reaper's idle clock on every cycle, while `_ensure_locked`'s digest-equality fast path keeps the
same generation reusable — so each repetition parks another orphan session and its callback
children on ONE live process, unbounded until listener or memory exhaustion.

So the generation is now **quarantined** instead: row 4 clears `_plan` and `_digest`, which
makes the next activation find the resident plan unservable and stand the generation down
through the ordinary path — parked for the drain when a card still needs it, killed outright
otherwise. Either way the process dies and takes the orphan with it. **The bound is therefore
at most one generation's sessions, released on the next activation or on idle retirement,
whichever comes first.** The cost is a respawn (~5s) on the next warm call after a transient
session timeout, which is the right trade: correctness over a warm-cache hit. Closing the
residual entirely would need the backend to expose a session id at request time rather than at
response time.

**Generation-owned spec cleanup closes the file-lifetime residual.** A hard gateway kill may
leave a private generation tree, and that tree publishes no agent mode globally. Its owner
marker carries gateway and runtime PID/start identities; the next gateway removes the tree only
when both are provably dead. Graceful shutdown removes each tree immediately after its process
kill succeeds, while a parked or unkillable process retains its own tree. Sentinel-owned files
from the former global location are cleaned at startup; unsentinelled files remain a documented
manual decision rather than being deleted on a name match.

### Measured latency

- Activation costs a fixed ~5.18s whether the spec carries one remote server or six, and an
  initialized process mints in ~5.4s. ACP `initialize`, the expensive half, is paid once at
  spawn, so one activation warms every card.
- **A challenge is half per-process and half per-session.** The PKCE verifier is a value in
  process memory and coexists with its peers (six proven live); the loopback callback *server*
  is one of the session's MCP children, so `session/terminate` reaps it -- popping the URL and
  destroying the handle left a `redirect_uri` whose port accepted a bare connect, then reset
  every real exchange with zero bytes. So the session is *held*, and redeemability takes two
  questions: `generation_is_live` (the process holds the verifier) **and** `activation_is_live`
  (the session still answers the redirect). Process liveness alone passed the
  terminated-session case.
- **A frame becomes readable only when something DRAINS the session queue.**
  `pop_pending_oauth_requests()` reads a list that only `drain_init` appends to, and
  `create_session` runs exactly one drain before it hands the handle over. The settle loop
  originally slept between pops, which consumes nothing -- so a provider whose `oauth_request`
  landed after that create-time drain's idle exit was unreachable however many rounds elapsed.
  Each wait is now a bounded `drain_init(duration=0.5, idle_exit=0.5,
  no_report_ceiling=0.0)`. The ceiling argument is load-bearing: it arms the idle shortcut at
  entry so the call cannot hold waiting for a "first report" this session already produced
  during `create_session`'s own drain. Six consecutive quiet drains end collection, while each
  newly collected provider renews that quiet budget. The absolute cap is six drain windows per
  expected provider -- 3 seconds times the roster size -- because a handle accepts at most one
  OAuth request per server. Progress can therefore carry a multi-provider activation beyond the
  old fixed 3-second cutoff without making the wait unbounded.
- **An adoption miss gets one last read from the process already paid for.** Each live warm
  session retains its provider roster internally. When Connect finds no adoptable table row, it
  first rebuilds the current candidate plan. The provider must still be visible and enabled,
  have a definitive absent-grant verdict, remain compatible with the configured entry, and ask
  for the same URL, scopes, and client ID the retained session activated. Only then does Connect
  re-run the same bounded collector on that session, materialize every attributable late frame
  through the ordinary claim, credential-screen, watcher, and settlement paths, and retry
  adoption before reserving a dedicated cold row. Any failed revalidation uses the cold path
  without reading the old handle. The roster and yielded-provider diagnostics stay internal;
  customers still see only the existing card states.
### Atomicity around an await

A mutation is either atomic by construction, or its cleanup runs in a `finally` /
`except BaseException` that re-raises. An `await` sitting between a state mutation and
that mutation's settlement, guarded only by `except Exception`, is the recurring defect
class here: a `CancelledError` inherits from `BaseException` and walks straight past
such a guard, leaving rows nothing withdraws, parked processes with no sweeper, forked
children, orphan specs, registered sessions with live loopback callback servers, or
generations with no reference left anywhere. Every mutation window in `warm.py` and its
`warm_runtime` owners is written to that rule.


## Disconnect

Removing the MCP entry and nothing else is not a disconnection — it hides one.
kiro-cli's stored grant artifacts would stay on disk, so the next Connect would
find a live refresh token and resume the old grant without asking, while the card
had already told the user this machine's connection was gone.

It works from every state a card can be in: connected, waiting, a sign-in that failed,
expired or was refused, or an entry no sign-in ever ran for. Nothing in it asks whether
the connection ever worked. On a card connected with an access token it removes the
token from the vault as well, and the open chats let go of it at their next message
(`drop_from_open_chats`), as after the token's own `DELETE`: a chat that takes a server
change live is told of it, and when one that cannot is open (Claude Code), the sessions
restart as after an MCP page change, conversations kept and running turns finished first.

### Three local things, and one thing that is not ours

`POST /api/connections/disconnect` disposes any in-flight mint (a grant arriving
moments after the user asked for the connection to be gone is not a race worth
keeping), then — in ONE locked transaction — removes the MCP entry from the
scopes that configure this provider and unlinks the stored grant artifacts.
After it, the sign-in a KAS Connect saved in Crew's grant vault is removed too
(its `tokens` and client registration entries, `mint_kas.forget_kas_sign_in`), because while
chats run on KAS the card's verdict reads that vault beside kiro-cli's cache.
Which ones is decided in the same locked census by the engine's identity, not
kiro-cli's: the vault keys a sign-in by `mcp_grant_kas.kas_connection_hash` (the
whole url trimmed and lowercased, query kept), kiro-cli its pair by `grant_key`
(path case kept, query dropped), so kiro-cli's sharing proves nothing about it in
either direction. An entry at `/MCP` shares no pair with `/mcp` yet reads its
sign-in; one at `/mcp?workspace=x` shares the pair yet reads a sign-in of its own.
`DisconnectScope.kas_sign_in_urls` is every owned url (the registry url, every
owned spelling, a retired url) whose identity no surviving entry holds, over the
holders the kiro-cli sharer test reads: every other entry in the census (open
projects' specs included) and the probe view, and the mirrored `slug` entries
when the purge is refused (`ownership._kas_sign_in_split`). A census gap keeps
every one, as it keeps every pair, and a holder url that is not an ASCII string
holds every one. A sign-in kept for a holder is a deliberate keep: it never lands
in `grantSurviving` or makes the audit `partial`, and while the vault may still
hold its tokens the holder is named in `grantSharedWith`. An entry that could not
be removed is reported in `grantSurviving` as `kas_saved_sign_in` and makes the
audit `partial`. The deletion runs inside `remove_provider_entry`'s locked
census-and-purge transaction (shielded, as the kiro-cli revoke is), never after
the lock is released: a holder added the moment the lock is free would otherwise
lose a sign-in the earlier census called unshared. The scope carries the outcome
(`kas_sign_ins_removed`, `kas_sign_ins_unproven`) and the handler only reports it.

What it deliberately does **not** do is revoke at the provider. Nothing in this
process can, only the provider can, so the response never claims the upstream
grant is dead and the card keeps offering the provider's revoke page. For an access
token it offers each page where the provider lists tokens (`tokenListPages` in
`providerForms.json`), because nothing here records which kind was saved. The copy
was already honest about this before the grant was actually being deleted; the
change here is that the behaviour finally matches it. **Cancel** still never
revokes: a cancelled *new* connect suppresses its own feedback, so a shared grant
would vanish silently. Only a deliberate Disconnect touches the credential.

### Why the response carries several answers

The artifacts are a **pair** (token + registration) and either half can fail to
unlink alone, so "the token went" is not the same fact as "the grant is gone",
and neither implies the config entry came out.

| Field | Established |
|---|---|
| `grantRemoved` | at least one artifact was unlinked by this call, or a stored access token was removed |
| `grantSurviving` | labels still on disk after an ATTEMPTED unlink, re-stat'd rather than inferred from what the delete loop believed it removed; `access_token` when a stored token could not be removed |
| `entryRemoved` | at least one scope configured this provider's endpoint under our slug, and that entry is gone |
| `grantSharedWith` | other entries pointing at the same endpoint, which is why the grant was deliberately kept |
| `grantCensusIncomplete` | a source the decision needed could not be read, so the grant was kept with no sharer to name |

A survivor is the one outcome that must not be rounded up. The card renders it
through `role="alert"` rather than `role="status"` — announced by a screen reader,
and pointing at the provider's revoke page — because a local grant outliving the
click is precisely the state this endpoint exists to prevent.

Only pairs this Disconnect actually **tried** to unlink are re-stat'd, which is
what makes that alert safe to fire on sight. A pair kept on purpose — for a named
sharer, or because the census had a gap — is still on disk *by design*, so
re-stat'ing it reported a correct refusal as a surviving artifact and forced a
precedence ladder to decide which survivors were real. Restricting the re-stat to
attempts deletes the ambiguity instead of ranking it: `grantSurviving` now means
failed unlink and nothing else, the audit needs no `or grant_shared_with` escape,
and the card's clause order carries no hidden claim.

### A grant is keyed by `grant_key`, so it is not always ours to delete

`grant_key` is a sha256 over origin + path, query dropped and path kept verbatim.
**One artifact pair therefore serves every entry whose URL hashes to that key**,
whatever those entries are called. That makes the revoke a wider act than the
purge beside it, and it needs its own ownership question, asked with the
credential's OWN identity function:

- Entry identity is `normalized_endpoint` on name **and** url — the pair the card
  matches on. It keeps the query (a query can select a different server) and
  strips a trailing slash.
- Grant identity is `grant_key` equality, because the artifacts are files *named
  by* `grant_key`. The two disagree in both directions: a `?workspace=` variant is
  a different endpoint but the same pair; a trailing-slash variant is the same
  endpoint but a different pair. Testing the credential with the endpoint
  comparator would delete a shared grant in the first case, and in the second
  strand a live one — reported as a deliberate keep.

The sweep reads the **raw specs**, disabled entries included (a switched-off
server still owns its grant), with the probe view unioned in, so neither
disabling an entry nor holding it only in agent config makes its grant deletable.

### One lock, one census

The destructive acts share one judgement, so they share one read and one lock
hold. Splitting them produced three data-loss paths of the same shape — ownership
decided over an incomplete census, or acted on outside the lock that judged it:

- **The census was incomplete.** Discovery merges exactly one agent spec
  (`kirocrew.json`), so a spec the user wrote by hand, or one an app materialized,
  was invisible — while kiro-cli authorizes from it and shares the pair the
  endpoint names. `spec_census` globs the whole agents directory alongside the
  `mcp.json` scopes, precisely because the specs that matter are the ones Kiro
  Crew does *not* own. An agent spec contributes sharers but is never a purge
  target: Kiro Crew does not own a user's agent file.
- **The purge was wider than the judgement.** Ownership was read from the merged
  winner while `_purge_server_config` removed the name from *every* scope, so a
  same-named entry in a lower-priority scope pointing elsewhere was deleted
  unseen. The purge now takes the scopes ownership matched
  (`_purge_server_config(scopes=...)`). Passing `None` still means every scope,
  which is what an uninstall wants — there the *name* is going away, not one
  endpoint under it.
- **The revoke ran after the lock released**, so an entry created at the same
  endpoint in that window lost a grant it had not yet used. Holding the lock
  across two `unlink` calls under the user's home is the accepted cost, and it is
  the exposure every other writer under this lock already has.

Both the purge and the revoke go through `_offload_config_write`, not a bare
`to_thread`: a cancelled request task would otherwise release the lock while the
worker is still working, letting a concurrent purge interleave with a stale
snapshot or reopening the revoke window this transaction closes.

**Fail closed, asymmetrically**, because the two acts need opposite evidence. The
revoke needs the *absence* of a sharer, which an unreadable source can hide, so
one unreadable source keeps the grant and says so — and "unreadable" covers every
shape that means *entries unknown*: unreadable bytes, malformed JSON, a directory
where a file should be (the unenumerable-agents-dir sentinel), and structurally
invalid documents (`[]`, `{"mcpServers": []}`). Only genuine absence and a
document that declares no entries read as empty. The purge acts only on
*positive* evidence — a scope it read and matched — so an unreadable scope is
simply not purged; refusing the whole request would leave the user unable to
disconnect because of a file with nothing to do with this provider. This is also
why `spec_census` does not call `_load_mcp_json_by_source`: that function warns
and skips an unreadable source, which is right for a view and wrong for a
destructive decision.

A sibling URL outside the provable set (non-ASCII or percent-carrying host,
dot-segment or non-ASCII path) fails closed as census-incomplete — see the
identity section. *Within* the provable set, a host Python's IDNA still refuses
(empty or >63-char label) is skipped rather than kept: kiro-cli serializes such
a host verbatim, it differs from the registry host, so its key provably is not
ours — and failing closed on it would let one junk line block every disconnect.
Enumeration of the agents dir goes through `os.listdir`, not `Path.glob`,
because glob suppresses scan errors: an executable-but-unlistable directory
yields zero entries with no raise, reading a hidden sharer as absent. A missing
directory (fresh machine) stays genuine absence.

Disconnect is **owner-only**, checked before the request is even parsed: this
endpoint deletes machine-global config and OAuth artifacts, the same server-side
boundary every mutating agents route enforces, and presigned dashboard links admit
non-owner subjects.

**The raw census is authoritative; the probe view does not get a second vote.**
`list_servers` is a merged read whose sources include the rendered agent config,
so a mirrored entry reappears there as a plain row with its provenance lost.
Judged again, a mirrored same-name query variant (same artifact key, different
endpoint) reads as an independent sharer and blocks the revoke while the purge
removes both entries — leaving the credential behind. So a configured row whose
`(name, url)` the raw census already carries is skipped: it has been judged once,
with provenance. A row the census does *not* carry still votes, so a source the
census misses can never lose a real sharer.

Residuals, stated rather than papered over: the handler awaits `cancel_mint` first, so a wedged teardown can keep a Disconnect busy for its shutdown timeout
(firing it as a task would let a grant arrive after the user disowned the
connection); the census reads the per-project `.kiro/agents` dirs of every OPEN
chat slot as well as the user-level one, so a project with no open slot is still
invisible (slot state is what the dashboard actually knows about the checkouts
kiro-cli runs in); and the transaction lock serializes
the gateway's own writers (the mcp.json writers and the agent-config PUT) but cannot serialize *external* writers — kiro-cli and hand
edits mutate the same census sources from outside the process, and a write of
theirs landing between the census read and the unlink is judged by a snapshot
that never saw it. No gateway-side lock can close that; it is inherent to
config files the gateway does not own.

Two sibling paths are knowingly left alone: removing the same server through the
plain MCP surface (`api_mcp_apply` → `_purge_server_config`), and removing it
from the Kiro global config through the REST handler
(`DELETE /api/mcp/servers/{name}`, which rewrites only that one file), both take
the entry out with no grant census and leave the grant pair on disk, so an
OAuth'd server uninstalled either way keeps a usable refresh token. The deferral
is deliberate rather than an oversight — nothing on either surface claims the
authorization was revoked, so neither produces the dishonesty this note exists
to remove, and revoking there would need the same ownership census this endpoint
runs, on paths whose callers include bulk edits that were never a withdrawal of
consent.

The rebuild runs **inside** this transaction, through the shielded offload. A
post-lock rebuild snapshots the config before a concurrent Disconnect's purge and
can write last, resurrecting an entry whose grant that transaction just deleted —
a configured provider with a dead credential, reachable with two dashboard tabs.
Nesting it is safe for a reason worth recording, because the opposite was assumed
once and was wrong: this endpoint holds the `~/.kiro/settings/mcp.lock` sidecar,
while `rebuild_agent_config`'s internal lock defaults to
`~/.kiro/agents/kirocrew.lock` (`apps/bridges._mcp_lock`). They are different
flocks, so the non-reentrancy that would otherwise deadlock never applies.

### Identity is the endpoint, never the entry name

The card matches a provider to an entry on **name and url** together
(`connectionProviderForServer`), and the purge honours the same pair. Removing by
name alone would delete a user's own server that merely happens to be called
`notion` because they clicked Disconnect on the Notion card. This is the rule
`l1_smoke` already keeps: a registry slug is a label a caller can collide with,
while an endpoint is the thing being talked to. When no scope configures our slug
at this endpoint, `entryRemoved` is false and nothing is purged — but the grant is
still ours to revoke, because it is keyed on the registry URL rather than on
whatever `mcp.json` currently holds.

The census judges ownership *first* and sharer-tests everything that is not ours
— including entries carrying our own name. A `notion` entry at a query variant
holds the same artifact pair (`grant_key` drops the query) while failing the
endpoint test, and a same-named agent-spec entry is never a purge target but
holds a grant like any other; keying the branches on the name let both fall
through the census entirely, which is how a same-named survivor lost its grant.

Two implementations compute the artifact key — this module and kiro-cli's WHATWG
url parser, which percent-decodes hostnames, IDNA-maps Unicode hosts and
normalizes dot-segments before hashing. So key equality is asserted only inside
the **provable set** (lowercase-ASCII LDH hosts, printable-ASCII paths free of
`%`, backslashes and dot-segments), where both serializations are byte-identical
by construction; any URL outside it is *unprovable* and fails closed as a
census-incomplete keep. `%6dcp.notion.com`, `/a/../mcp` and `/a\..\mcp` all name
the registry pair under WHATWG while hashing elsewhere here — the last one
because WHATWG folds `\` to `/` *before* removing the dot segment, while
`path.split("/")` sees one opaque segment and the dot-segment guard never fires,
so the backslash has to be excluded on its own. Guessing on either side of that
divergence is how a live consent dies. And because ownership is
endpoint-keyed (slash-insensitive) while the pair is artifact-keyed
(slash-sensitive), **every owned key's pair is judged and revoked separately**: an
owned entry at `<url>/` holds its own pair, and revoking only the registry key
would purge the entry while its real credential survives behind "Disconnected
locally". Sharers are therefore tracked **per key** — a sharer of the registry
pair says nothing about an owned trailing-slash pair nobody else uses, and one
flat flag skipped that pair's revoke while the purge still removed its entry.

**A mirror is not a sharer.** `_purge_server_config` strips the entry from the
rendered `<agents>/kirocrew.json` and from every `scope.agent_mcp_file` itself, so
those entries are reflections of the scopes this transaction is purging rather
than independent grant holders — counting them made an ordinary Disconnect see its
own reflection as a sharer and skip the revoke *every time*, which is the failure
mode where the feature silently never fires and no census-mocking test can see it.
A mirror is only an entry the transaction removes or re-derives from the purged
default agent (`ownership._is_mirror_spec`): `kirocrew.json` itself, the worker spec
the rebuild derives from it again (only when its installer would accept the file,
`_foreign_worker_spec_reason`), and a `kirocrew-skill-view-*.json` view whose ownership
record binds the file as it is now and names the default agent
(`agent_sdk.drivers.acp_skill_views.skill_view_owned_source`), which the next session
re-projects. A view whose record names the worker is a mirror too, but only while
the worker spec beside it passes the same `_foreign_worker_spec_reason` test; a view
of a worker spec the user wrote keeps its grant. A record that outlived its view proves nothing about a spec written at
that name later, so the census never judges a view by its name alone. Every other
spec is an `agent:` sharer, the other
`OWNED_KIRO_AGENT_FILES` included: their installers keep an entry from an `agent.json`
override or a customized copy that the purge never edits. A file that cannot be read,
a view no record binds and a check that raises all read as a sharer, so
damaged state never aborts the Disconnect.
A hand-written agent spec is the opposite: Kiro Crew never writes it, so its entry
keeps its own grant and must be able to block a revoke. The exclusion is scoped to
the justification — with nothing owned the purge does not run, so a mirrored entry
is a real holder again and blocks normally.
The census-incomplete user copy says a source "could not be read";
for an unprovable entry URL that is a slight imprecision (the file was readable,
the entry could not be safely compared) accepted to avoid a 13-bundle string
change — the essential claim, that another user of the grant could not be ruled
out, is exact.

### The credential boundary

The artifacts are stat'd and unlinked, never opened. kiro-cli owns the OAuth
chain and its store ([mcp-oauth-ownership.md](../../architecture/design-notes/mcp-oauth-ownership.md)); the
gateway may observe and delete, never read. A regression test pins it by making
`open`, `read_text` and `read_bytes` raise for the duration of a revoke. Every
one of those stats runs off the event loop, because they touch paths under the
user's home and stall as long as a network mount does. `surviving_grant_artifacts`
keeps `artifact_presence`'s three-valued answer rather than collapsing it: an
unreadable artifact counts as surviving, since reporting it gone would claim this
machine's connection is dead while a usable refresh token may still be there.

The single-file `{sha256}.json` form that shares the cache directory belongs to
AWS SSO and is deliberately never touched.

### Deferred: proving the grant still works

Upgrading **Check now** from an MCP-level probe to an authenticated round-trip is not
here. It needs a provider HTTP probe and a real runtime activation (kiro-cli holds
the bearer), plus a verdict vocabulary reconciled against the status enum that
shipped with the tiers note. Check now is not broken today; it performs a real
probe, just a shallower one than its name suggests. Splitting it keeps the
security-relevant fix from waiting on the expensive one.

## Launch gates: automated L0/L1 and manual L2

A visible Connect card is a promise the flow works; each rung of the launch
ladder asserts something the rung below structurally cannot:

| Rung | Where | Needs an account? | Asserts |
|---|---|---|---|
| **L0** | `connections-l0.yml`, nightly, every branch | no | the provider's PUBLIC OAuth metadata still matches the committed `l0_expectations` |
| **L1** | `connections-l1.yml`, scheduled, opt-in box | yes, one human click per provider, once | a grant that exists still works against the live endpoint |
| **L2** | manual, at the flag-flip gate | yes | the UI walk-through a human has to actually see (see the Connections manual test SOP) |

L0 never authenticates, so it cannot prove a *connection*; L2 costs a human
every time. L1 sits between: one consent click, then automated.

### What a green L1 run actually proves

**Kiro Crew holds no token.** kiro-cli owns the OAuth chain and injects the
bearer inside its own process ([mcp-oauth-ownership.md](../../architecture/design-notes/mcp-oauth-ownership.md)),
so an exchange opened from the harness carries no credential for a managed
provider, and the live endpoint answers with an OAuth challenge -- exactly as it
answers the dashboard's probe. The verdict vocabulary is built around that fact:

| Verdict | Green? | Established |
|---|---|---|
| `PASS` | yes | the exchange ran through `initialize` and `tools/list` non-error, and the registry `smoke_fixture` tool is still advertised. Reachable for an entry that carries its own credential, or an unprotected server |
| `GRANT_HELD` | yes | the grant is still on disk **and** the endpoint is reachable and still answers a well-formed challenge. Does **not** prove a tool call would succeed |
| `NEEDS_RECONSENT` | no | a credential this process presented was refused, or an authorization error came back mid-exchange. A human must re-approve |
| `FAIL` | no | reached and wrong, or unreachable: non-2xx with no challenge, 5xx, timeout, transport error, broken `tools/list`, fixture tool no longer advertised |
| `SKIPPED` | yes | not a configured MCP server here, no grant for it, or the entry's endpoint does not match the registry `mcp_url`. **L1 never initiates consent** |

Each row also carries `depth` (`tools_list` / `challenge` / `none`), so how far
the exchange got is never inferred.

### The sweep never calls a tool

It stops at `tools/list`. A `tools/call` issued from here would reach the
provider outside the governed dispatch path, so a tool an enterprise policy
denies would be invoked anyway and no SEL event would record it — an unaudited
side channel is a worse outcome than a narrower verdict. The registry's
`smoke_fixture` is therefore used for its NAME only (`tools/list` already
answers whether it is still advertised); exercising it belongs to the ACP-side
slice below, where kiro-cli's own governed, audited dispatch owns the call.

### Runbook for a failing lane

| Symptom | What it means, what to do |
|---|---|
| `vacuous`, every provider `SKIPPED` | No grant is seeded, and seeding IS the one-time consent click: on the box, open Connections and click Connect per provider. Lower `--min-exercised` only if you mean "cover fewer providers" |
| `NEEDS_RECONSENT` | The grant is spent (expired refresh token, or revoked upstream). A human re-approves on the card |
| `FAIL` | Usually a provider-side change to its MCP surface: read their changelog before editing our registry |
| "exceeded its total timeout" | The provider outlasted its whole budget, not one request's. Raise `--timeout` only for a known-slow provider; otherwise treat as `FAIL` -- a session cannot get a tool out of it either |

### The decision that shaped this: a challenge is not a failure

A tokenless 401 is what a **healthy** authorized provider returns under runtime
custody, so grading it `NEEDS_RECONSENT` would hold the lane permanently red, and
a lane nobody believes is worse than no lane. The challenge is therefore its own
verdict, and `NEEDS_RECONSENT` means an attributable rejection. A tokenless `403` with no `WWW-Authenticate` grades
`FAIL`, not `NEEDS_RECONSENT` — an edge proxy or geo block reads identically,
and a consent verdict would send a human to re-approve a healthy grant.

### A run that exercised nothing is not green

With no seeded grants every provider is `SKIPPED` and the aggregate would be a
cheerful `ok` establishing nothing. `--min-exercised N` (the lane passes `1`)
makes that `vacuous`, nonzero. `GRANT_HELD` counts as exercised; `SKIPPED` not.

### Grant presence is observed, never read

`grant_present` aliases `mcp_grant.grant_presence` rather than copying it —
this slice's dedupe obligation, pinned by identity in the tests; the key
formula and cache-dir resolution are pinned transitively, since it derives
both internally (a drifted copy grades a live connection `SKIPPED` while the
card says connected). Presence is a `stat` of the paired
`{sha256}.token.json` + `{sha256}.registration.json` artifacts and opens
neither, so no token byte can enter the process, report, or a log line; the
single-file `{sha256}.json` SSO form is deliberately not consulted, and a test
fixture makes any *open* of either artifact an outright failure. L1 calls the
synchronous presence helper and emits no SEL read audit, unlike mint's use of
`grant_observed`: that covers a Connect flow acting for a remote caller, whereas
this is an operator's own CLI, `l0_probe`'s class.

### Authenticated enumeration belongs to the on-demand Test action

The scheduled L1 sweep remains deliberately tokenless: it has no interactive
agent session, so a runtime-custody provider still tops out at `GRANT_HELD` and
stops before `tools/list`. That verdict continues to mean only that a grant
artifact exists and the live endpoint still issues a valid challenge.

The Connections card's owner-only `POST /api/connections/test` (a card that uses an
access token checks through `POST /api/mcp/probe/{name}` instead) closes the
listing gap through the runtime instead of widening this harness. It starts a
promptless kiro-cli ACP session under the real `kirocrew` agent and executes two
native commands, with no model turn:

1. `/mcp` reads kiro-cli's MCP-manager status and per-server tool count. A
   `running` row means kiro-cli authenticated the server and completed the
   provider's `tools/list`; loading, failed, disabled, missing, or malformed
   rows are failures rather than empty tool sets.
2. `/tools` reads the final agent-exposed inventory. Only rows whose source is
   `mcp:<provider alias>` count, so a server that advertises tools but is not
   mounted by the agent is honestly reported as exposing none.

The 200 response is always one of three verdicts, each with a stable `code` and
`toolCount`: `usable` (`tools_available`, count > 0), `no_tools`
(`no_tools_exposed`, count 0), or `failed` (a specific runtime/inventory code,
count 0). The path returns no tool descriptions or credential material and,
like L1, never issues `tools/call`; provider dispatch remains exclusively on the
governed, audited agent path.

### Running it by hand

`python3 -m kiro_crew.connections.l1_smoke --report connections-l1-report.json` (under a
pipx/venv install, use that environment's interpreter). `--min-exercised 1`
reproduces the lane's gate; `--concurrency`/`--timeout` are in `--help`. Both
`l0_probe` and `l1_smoke` send each request through the proxy
`http_proxy.resolve_proxy` picks for its URL (the environment's HTTPS, HTTP or
ALL entry, else, when no proxy variable besides `NO_PROXY` is set, the OS
settings, honouring `NO_PROXY` and the host's bypass list), so a probe
behind a corporate proxy reaches the provider. A configured route whose scheme
is not HTTP or HTTPS raises a credential-redacted `ProxyUnavailable`; neither
probe silently connects around it.

## The registry roster

Every entry in `src/kiro_crew/connections/registry.json`, what stands between it
and the Connect grid, and the category it fills. `category` is a closed
vocabulary (`registry.PROVIDER_CATEGORIES`) so the coverage diff against the
ChatGPT and Claude connector directories is bucket-for-bucket; nothing mints,
mounts or gates on it.

| Provider | Category | Tier | Auth (DCR / PKCE) | Read-only shape | Grid | What the gate still needs |
|---|---|---|---|---|---|---|
| Notion | collaboration-docs | 1 | yes / yes | none (one combined grant) | shown | — |
| Linear | project-management | 1 | yes / yes | dedicated `/mcp/readonly` endpoint | shown | — |
| Atlassian (Jira, Confluence) | project-management | 1 | yes / yes | trim on the consent page | shown | — |
| Stripe | payments-finance | 1 | yes / yes | tool-level | shown | — |
| Vercel | developer-tools | 1 | yes / yes | none | shown | — |
| GitLab | developer-tools | 1 | yes / yes | none (single `mcp` scope) | shown | — |
| GitHub | developer-tools | 2 | **no** / yes — pre-registered client (`auth.mode`) | read-only server variant | shown as "needs configuration" until an operator enters a client; Connect after | manual launch-gate check with an operator-registered app ([runbook](../../guides/oauth-app-registration/github.md)) |
| Superhuman Mail | calendar-email | 1 | yes / yes | none | gated | logged-in revoke-surface check |
| Sentry | developer-tools | 2 | yes / yes | grant only the `inspect` + `docs` skills | gated | manual launch-gate check (L2 SOP) |
| Supabase | developer-tools | 2 | yes / yes | installs `?read_only=true` | gated | manual launch-gate check |
| Airtable | data-analytics | 2 | yes / yes | decline the `*:write` scopes at consent | gated | manual launch-gate check |
| PayPal | payments-finance | 2 | yes / yes | none — live endpoint moves money | gated | manual launch-gate check; sandbox first |
| Asana | project-management | 2 | **no** / yes — pre-registered client (`auth.mode`) | none (single `default` scope) | shown as "needs configuration" until an operator enters a client; Connect after | manual launch-gate check with an operator-registered app ([runbook](../../guides/oauth-app-registration/asana.md)) |
| Figma | design | 2 | yes / yes | Dev seat is read-only outside drafts | gated | manual launch-gate check |
| Canva | design | 3 | yes / yes | none | hidden | Canva allow-lists the redirect URI per client |
| Dropbox | file-storage | 3 | yes / yes | `/dash` search server (Dash plan) | hidden | Dropbox honours DCR only for its trusted-client list |
| Miro | design | 2 | yes / yes | none — `boards:read` advertised but consent cannot drop `boards:write` | gated | manual launch-gate check |
| Webflow | design | 2 | yes / yes | none (per-tool grant, each tool bundles read and write) | gated | manual launch-gate check |
| Netlify | developer-tools | 2 | yes / yes | none — `read` scope is not enforced by the broker; call only `*-services-reader` | gated | manual launch-gate check |
| Amplitude | data-analytics | 2 | yes / yes | request `mcp:read` only | gated | manual launch-gate check |
| Mixpanel | data-analytics | 2 | yes / yes | none (analysis scopes only; role-limited) | gated | manual launch-gate check |
| Cloudflare (Workers Bindings) | developer-tools | 2 | yes / yes | none — fixed `workers:write` + `d1:write`; `observability` host is the read-only sibling | gated | manual launch-gate check |
| Hugging Face | developer-tools | 2 | yes / yes | request `read-mcp` only; installs `?login` so the server demands a grant | gated | manual launch-gate check; L1 must not read an anonymous 200 as a held grant |
| Zapier | developer-tools | 2 | yes / yes | manual server configuration at mcp.zapier.com | gated | manual launch-gate check |
| Square | payments-finance | 3 | yes / yes | tick `*_READ` permissions only at consent | hidden | Square admits MCP clients from an allowlist (developer-forum request) |
| Postman | developer-tools | 2 | yes / yes | installs `/minimal` (no delete tools); no scope picker | gated | manual launch-gate check |
| Neon | developer-tools | 2 | yes / yes | installs `?readonly=true` | gated | manual launch-gate check |
| Prisma | developer-tools | 2 | yes / yes | none (only `workspace:admin`) | gated | manual launch-gate check |
| Todoist | project-management | 2 | yes / yes | none — the server lists only `data:read_write`; the entry adds `data:delete` and leaves out `project:delete` | gated | manual launch-gate check, including two sessions held past the one-hour token expiry (refresh tokens rotate on every use) |
| Gmail | calendar-email | 2 | **no** / yes — pre-registered client (`auth.mode`) | request `gmail.readonly` only | shown as "needs configuration" until an operator enters a client; Connect after | Google Workspace Developer Preview enrollment of the Cloud project; manual launch-gate check with an operator-registered client ([runbook](../../guides/oauth-app-registration/gmail.md)) |
| Google Drive | file-storage | 2 | **no** / yes — pre-registered client (`auth.mode`) | request `drive.readonly` only | shown as "needs configuration" until an operator enters a client; Connect after | Google Workspace Developer Preview enrollment of the Cloud project; manual launch-gate check with an operator-registered client ([runbook](../../guides/oauth-app-registration/google-drive.md)) |
| Google Calendar | calendar-email | 2 | **no** / yes — pre-registered client (`auth.mode`) | request the three documented read-only scopes | shown as "needs configuration" until an operator enters a client; Connect after | Google Workspace Developer Preview enrollment of the Cloud project; manual launch-gate check with an operator-registered client ([runbook](../../guides/oauth-app-registration/google-calendar.md)) |
| Google Sheets | collaboration-docs | 2 | **no** / yes — pre-registered client (`auth.mode`) | request `spreadsheets.readonly` + `drive.readonly` | shown as "needs configuration" until an operator enters a client; Connect after | Google Workspace Developer Preview enrollment of the Cloud project; manual launch-gate check with an operator-registered client ([runbook](../../guides/oauth-app-registration/google-sheets.md)) |
| Google Docs | collaboration-docs | 2 | **no** / yes — pre-registered client (`auth.mode`) | request `documents.readonly` + `drive.readonly` | shown as "needs configuration" until an operator enters a client; Connect after | Google Workspace Developer Preview enrollment of the Cloud project; manual launch-gate check with an operator-registered client ([runbook](../../guides/oauth-app-registration/google-docs.md)) |
| Google Slides | collaboration-docs | 2 | **no** / yes — pre-registered client (`auth.mode`) | request `presentations.readonly` + `drive.readonly` | shown as "needs configuration" until an operator enters a client; Connect after | Google Workspace Developer Preview enrollment of the Cloud project; manual launch-gate check with an operator-registered client ([runbook](../../guides/oauth-app-registration/google-slides.md)) |
| TickTick | project-management | 2 | yes / yes | none — `tasks:read` and `tasks:write` are the whole `scopes_supported` list and there is no read-only endpoint; the entry's `gotcha_copy` names the delete tools | shown | — |
| Railway | developer-tools | 2 | yes / yes | none — `workspace:member` is the only scope the resource metadata publishes; the consent screen picks the workspaces, and the entry's `gotcha_copy` names the deploy and delete tools | gated | manual launch-gate check, including a `tools/list` against the hosted tool roster Railway documents and a session held past the access-token expiry (Railway documents refresh tokens only for `offline_access`, which the entry does not request) |
| Quo | calendar-email | 2 | yes / yes | request `read:account`, `read:conversations` and `read:calls` only | gated | manual launch-gate check, including which tools a read-only grant can still call and whether Quo lists the grant anywhere a user can revoke it (its docs name the client's Disconnect and an RFC 7009 revocation endpoint) |
| Slack | collaboration-docs | 2 | **no** / yes — pre-registered client with a secret (`auth.mode`, `confidential` true) | read user scopes only (search, history, lists, files, canvases) | shown as "needs configuration" until an operator enters a client ID; Connect after | manual launch-gate check with an operator-registered internal app ([runbook](../../guides/oauth-app-registration/slack.md)) |

Tier is provider *categorization* (see the tiers note above), never mint
latency: tier 3 means the vendor gates clients by allowlist or waitlist, so
`vendor_approval_pending` is true and the loader refuses `launch_gate_passed`
for it; the entry exists so the nightly L0 probe watches the metadata and the
banner allowlist stays registry-derived while the admission is pursued. The
MCP Servers row reads it too: on the Kiro Agent harness, a server at a tier-3
`mcp_url` with no `clientId` of its own reads **Sign in needed**, and its details name
the vendor (`vendorPendingProviderForServer`, see
[mcp.md](../../architecture/mcp.md)).

### How an entry gets in, and what each rung buys

1. **Industry baseline.** The candidate is listed by at least one of the two
   connector directories, ChatGPT's or Claude's. Being listed by both, or
   filling a category the registry has none of, is what orders the backlog,
   not what admits an entry: a single-directory listing is a sufficient floor
   because rungs 2–4 hold the entry launch-gated, so registering it changes
   nothing a user sees until rung 5. The comparison lives in the research note
   `research/connectors-industry-baseline.md` in the operator workspace, not in
   this tree; this section records only the outcome. Of the roster above,
   Zapier, Postman, Neon, Prisma and Square are single-directory listings; the
   rest are listed by both.
2. **Public remote MCP with OAuth discovery.** The vendor hosts the server and
   publishes RFC 9728 protected-resource metadata naming an RFC 8414 issuer.
   Without that the L0 probe has nothing to assert and the entry cannot exist.
   A vendor that publishes the metadata but refuses dynamic client
   registration (GitHub, Asana, Google Workspace, Slack, HubSpot, Box) clears
   this rung as a **pre-registered** entry — see "Pre-registered OAuth clients"
   below; a vendor with no fixed public endpoint at all (Microsoft 365,
   Snowflake, Databricks) still fails it and would need a Kiro-built
   connector, which is a different product decision.
3. **L0 green in record mode, then strict mode.** `l0_probe --record` captures
   DCR, PKCE and the issuer; a strict run must then pass with those values
   committed. Issuers are compared as exact strings (RFC 8414 §2) with exactly
   one equivalence, `l0_probe.same_issuer`: an issuer whose path is empty
   equals the same issuer with path `/` (RFC 3986 §6.2.3), which is the
   root-slash disagreement Google and Box publish between their PRM and AS
   documents. A trailing slash after a **non-empty** path (`/tenant/` vs
   `/tenant`) remains a mismatch by design and is pinned by tests — that is the
   realm-substitution boundary the strict comparison exists for. Pre-registered
   entries record the vendor's DCR value but are not held to it.
4. **Banner allowlist.** The issuer's `authorization_endpoint` is added to
   `security.exfil_oauth._OAUTH_AUTHORIZATION_ENDPOINTS` and the consent-URL corpus,
   or the fail-closed banner blocks every connect.
5. **Manual launch gate (L2).** A human walks Connect → consent → Connected →
   Test → Disconnect on a pod and records the revoke surface; only then does
   `launch_gate_passed` flip and the card ship.

Rungs 1–4 are what this roster's gated entries have; rung 5 is what they wait
on.

## The page: cards, a panel and a dialog

One page holds three surfaces, and a new state or a new piece of copy lands in
exactly one of them.

| Surface | What it holds | What it never holds |
|---|---|---|
| **The card** | The name, what an agent can reach, one status word, one button, a menu (**Reconnect**, **Change keys**, **Disconnect**) | Facts about the connection, setup steps, explanations |
| **The panel**, opened by **Manage** beside the cards (in their place on a phone or in a column under 640 px) | Address, access, sign-in date, last check, where it is on, the note about Bots, and one choice per tool: **Always allow**, **Ask**, **Off** | Setup steps |
| **The setup dialog**, opened by **Connect** or **Change keys** | The steps at the provider, each value its form asks for with a copy button, and the fields to fill in | Anything about a connection that works |

**Two groups.** **Your connections** lists every card with an entry of its own,
**Available** the others. A search filters both, and clears itself when a link
(`?provider=<slug>`, `?highlight=connections.oauth-client-<slug>`) names a card it
would hide. The search text survives leaving the page for the tab's lifetime. A card
that changes group is one element and slides there (`useGroupMoves`, shared with the
MCP Servers page); with reduced motion it is there at once.

**One vocabulary.** A card says one of eight words: **Connected**, **Signed in**,
**Sign in needed**, **Can't connect**, **Not checked**, **Blocked by policy**, **Off**,
**Checking…**. The meaning is the word's tooltip. `connectionsPageView.ts` folds the
states of `connectionStateFor` into them, and only **Sign in needed** and **Can't
connect** put a second button (**Sign in**, **Reconnect**) on the card. A probe error
is never folded into a word alone: the panel shows it whole.

**One thing at a time on a waiting card.** "Opening X…" until there is an address,
then "Finish in your browser" with **Open again**. The address field for a last page
that did not load is behind "Last page didn't load?". **Cancel** replaces every other
button.

**Where a caveat goes.** A caveat is what the user should know before the press.

- All of it sits behind the one amber icon beside **Connect** (`PrerequisiteTip`): what
  the provider needs ("Needs GitLab Duo turned on.", "Needs a one-time setup."), that
  the sign-in lets agents write as well as read, the backend caveat, a stored sign-in,
  and the redirect address an organization's admin must allow. Several of them join in
  one bubble. Never a band on the card: every card in the grid would pay for prose that
  is read once.
- A caveat about a connection that is already there is not one of these. When the chat
  harness cannot use the kind of sign-in a connected card holds, the card says so in one
  muted line (`chat_use_lacks_oauth`), because its status word would claim more than a
  chat can do.
- What a sign-in needs from the user first is a step in the dialog, not a caveat.
- What an action did is one line on that action's own card, and so is the verdict of a
  sign-in that failed. Where the panel takes the cards' place, the panel shows it.
- What **Disconnect** does, who shares the sign-in and where to end it at the
  provider is the body of its confirm.

**Disconnect is in every state that has an entry**, including off, blocked by policy
and waiting for a sign-in, from the menu and from the panel.

**Google is one card.** Its six products share one OAuth client, so **Connect** asks
which products to connect, copies the redirect addresses of all six at once and takes
one set of keys. It copies all six whatever is ticked, because the save stores the keys
for all six. A browser opens one tab for one press, so the other products wait on the card
as "Next: Drive" with **Continue**. Only a sign-in to a Google product moves that queue,
and the offer waits while the sign-in started last shows an error: the next product would
most likely stop at the same place. An error of another product does not hold it back.
The panel lists the six with a status each. A product with a client of its own (its
Client ID differs from the shared one, or it was saved alone) has its own **Change
keys** there, connected or not, and that dialog is about the one product. A product with
half a pair of its own cannot be ticked in the shared dialog, which links to its own.
**Remove keys** is offered wherever there is something saved to remove.

**Saved is not applied.** A save, or a tool choice, can be stored while the agent spec
could not be rewritten. The dialog then stays open with the notice and does not start a
sign-in on its own; a second press goes on, and the card keeps the notice. A tool choice
goes through `/api/mcp/apply` (`toolOverrides`), which writes the entry the row was read
from. **Ask** is off while the approvals could not be read, or while the only approval
is one the page cannot take back.

**On in names places, not harnesses.** The Kiro Crew switch is for every chat here,
whichever harness runs it, so there is no switch per harness; a tip beside **On in** says
so, with the same words on the MCP Servers page. A harness's own config file is another
place, which only an edition can add (`extra_mcp_scopes()`, [mcp](../../architecture/mcp.md)).

**A pasted token is not a sign-in.** Its access row says "Set by the token", since the
page cannot read what the token allows. Its check is its only verdict, so one that is
left out of the checks after repeated failures reads **Can't connect**. **Reconnect**
clears those failures, checks again and keeps the token; saving a token does the same.
The gateway does not share it (`mcp_server_token_not_shared`), so the panel has no switch
for Kiro CLI and IDE.
The pages where it is ended are the provider's own token lists (`tokenListPages` in
`providerForms.json`, one page per kind of token, since the page cannot tell which kind
was saved), not the page for authorized apps. **Disconnect** is one call,
which removes the token with the entry.

**Keys come before the first sign-in.** **Connect** on a pre-registered provider waits
for the first status answer: before it, the page cannot tell a provider that still
needs its keys, and the press would start a sign-in that fails and leaves an entry
behind. Keys that are saved while the card has no entry stay reachable there, as
**Change keys** under what the card can reach.

**The registry's `prerequisite_copy`** names a provider's requirement in full, and the
page does not print it: the icon has the short note, and GitLab's steps
(`prerequisite_gitlab_steps`, held to the registry's words by a test) come with a
check that finds no tools.

A card whose provider has a grant but no entry the card manages (the slug at
the registry endpoint) stays under **Available**, for example when the endpoint is
configured only in a user's own agent spec, which `/api/mcp` does not list: the
card has no entry for Disconnect or a check to act on. The status feed
still reports `grantPresent: true`, so the tip beside **Connect** says the user is
already signed in but Kiro Crew is not set up to use it yet, and that Connect sets
it up, using the saved sign-in when it can, so it may still ask to sign in again
(`stored_sign_in_no_server`). The hedge is deliberate: the kiro-cli mint
validates and reuses an existing grant for the same endpoint URL, but a
Crew-held provider's Connect (`crew_oauth.start_mint_row`) always starts a new
sign-in.

## Pre-registered OAuth clients

Most providers let kiro-cli register a public OAuth client at runtime (RFC 7591),
so nothing about the client exists before the first Connect. A provider that
refuses that carries an `auth` block in the registry:

```json
"auth": {"mode": "preregistered", "confidential": true, "redirect_host": "127.0.0.1",
         "redirect_port": 48101, "registration_guide": "oauth-app-registration/github.md"}
```

`registry.py` validates the block (`_validate_auth`): the mode vocabulary is
closed, a `dcr` block carries nothing else, a `preregistered` block names
`confidential`, a unique `redirect_port` in 1024–49151, an optional
`redirect_host` of `127.0.0.1` (default, RFC 8252 §7.3) or `localhost` (for a
vendor whose HTTPS exemption names only that host — HubSpot refuses IP
literals), and a runbook under `docs/guides/oauth-app-registration/`. The
callback path is the constant `CALLBACK_PATH = "/callback"`, so
`registry.redirect_uri(provider)` is the one string both the runbook prints and
the runtime pins: `http://<host>:<port>/callback`. A shipped `redirect_host` /
`redirect_port` is immutable: every operator who followed the runbook has
registered that exact URI in a vendor console Kiro Crew cannot reach, so changing
it silently breaks each of their apps until they re-register. Retire a port by
adding a provider, never by renumbering one;
`test_connections_registry_auth.py` pins the shipped values so a change fails
loudly. Shipped ports: GitHub 48101, Asana 48102, Google Drive 48103, Gmail
48104, Google Calendar 48105, Google Sheets 48109, Google Docs 48110, Google
Slides 48111, Slack 48106 (on `localhost`, the only plain-http host Slack accepts);
48107–48108 are reserved by the HubSpot and Box runbooks.

**Google Workspace.** The six Google entries (Gmail, Drive, Calendar, Sheets,
Docs, Slides) are ordinary pre-registered entries, one card and one stored
client each. Google lets one OAuth client carry many redirect URIs, so one
user-owned Google client can serve all six: the user registers every card's
redirect URI on it and saves it once (`oauth-app-registration/google.md`, with
`scripts/google-oauth-setup.sh` / `.ps1` doing the gcloud part). All six
entries point `registration_guide` at that one guide. Storage stays per card:
nothing in `oauth_clients.py` links the six. One Save in the Google dialog that
carries a Client ID and a new secret (a whole pair) sends the same PUT to every Google
product (`isGoogleSlug` in `connectionsLinks.ts`: `gmail` or a `google-` slug) that has
no client of its own; a product that fails is named in the error and Save stays
available to retry. Decision record: `rfc-connections-mcp-layout.md` §2.8.

**Where the client lives.** `connections/oauth_clients.py` resolves it with a
fixed precedence — environment
(`KIROCREW_CONNECTIONS_<SLUG>_CLIENT_ID` / `_CLIENT_SECRET`, the container and
CI shape) over `config.json` (`connections.oauth_clients.<slug>.client_id`, the
public half) and the vault (`CONNECTIONS_<SLUG>_CLIENT_SECRET`, the secret
half), with the registry's own `client_id` as a last-resort default for the id
only. `resolve_oauth_client` answers `None` when what is stored cannot attempt
an authorization (no id, or a confidential client without a secret), and
`oauth_client_view` is the dashboard shape, which by construction never carries
a secret value. Only the gateway reads the environment secret: each
`KIROCREW_CONNECTIONS_<SLUG>_CLIENT_SECRET` of a pre-registered provider is in
`sandbox_tiers._AGENT_DENIED_ENV_KEYS`, so agent processes and cron children
start without it, and the cron vet's by-name scan leaves these names out
because no cron child can read them.

**How it reaches kiro-cli.** kiro-cli's remote-MCP `oauth` block accepts
`clientId`, `clientSecret` (when both are set DCR is skipped and the secret is
presented at the token endpoint) and `redirectUri` (pins the loopback host, port
and path). `agent._apply_operator_oauth_client` writes the three at agent-spec
emission for a server whose name is the provider slug **and** whose URL is the
registry `mcp_url` (`provider_for_server` — name alone would land an operator's
client on a hand-authored stranger); `warm_runtime.spec_plan._registry_server_entry` does the same
for the premint path and answers `None` for an unconfigured provider so nothing
warms against a vendor that will only say "unknown client". The mint spec copies
the emitted entry verbatim, so the cold path inherits it.

**Google consent links ask for offline access.** Google issues a refresh token
only when the consent link carries `access_type=offline` (and re-issues one on a
repeat consent only with `prompt=consent`). Neither engine sends either: KAS
(`@kiro/agent`) and kiro-cli v2 build the authorize URL from fixed fields and
have no config key for extra parameters, so a Google grant would expire after
about an hour. Crew reads every consent URL before any surface shows it, so
`acp/oauth_offline.py:with_google_offline_access` sets both parameters as the
URL is read off the wire (the kiro-cli init drain and mid-turn frame, and the
session handle's `_accept_oauth_request`, which is also where a KAS
`_kiro/openExternalUrl` link lands). The Connections card mint, the warm table
and the chat banner all read those URLs, so each gets the same link. Only a URL
whose scheme is `https`, netloc exactly `accounts.google.com` and path exactly
`/o/oauth2/v2/auth` changes; any existing `access_type` / `prompt` is replaced,
and every other query segment (PKCE, `state`, `redirect_uri`, `scope`) keeps its
bytes and order, so the engine's code-for-token swap is unchanged. Every other
server's link is untouched. `security/exfil_oauth.py` already allows both names.
`prompt=consent` is deliberate: Google then shows its consent screen on every
re-authorization, even when a refresh token already exists. That is the accepted
cost, because without it a repeat consent returns no new refresh token; do not
drop the parameter to save the extra screen.

**Which backend can use it.** The client reaches a chat's sign-in only through
the remote MCP entry's `oauth` block, and only kiro-cli reads that block
(`ACP_BACKENDS_REMOTE_MCP_OAUTH`, asked as
`SessionCapabilities.honors_remote_mcp_oauth`). KAS engines before 0.66.104 had
no slot for it (#27711); from 0.66.104 KAS takes a public client's `clientId` and
`redirectUri`. A block that names a `clientSecret` reaches only an engine that
announces `mcpOAuthClientSecret` (0.66.135, with `agent.kas_persist_mcp_sign_in`
on): Crew sends it without the secret and the secret through
`_kiro/mcp/oauth/setClientSecret` (`acp/kas_client_secret.py`); every other engine
gets no block (`kas_engine_features.carry_oauth`). Every pre-registered provider
is confidential, and this page is read before any engine runs, so it cannot tell
whether a KAS chat will take the secret: KAS stays out of the set (#41723). A pre-registered provider's Connect
therefore keeps the kiro-cli mint on every backend (the KAS route above excludes
it), so Connect stays available and the grant it writes is real for kiro-cli
chats; whether a KAS chat can use that grant is not established. So while the resolved `agent.acp_backend`
lacks the capability (Bot threads are not read: that field resolves to KAS on every install),
`/api/connections/status` marks every pre-registered row `backendLacksOauth`,
connected or not. While that backend is not KAS either (`chat_backend_is_kas`), every
DCR card (`crew_oauth.DCR_SLUGS`) carries it too: its Connect runs on kiro-cli, whose
grant such a chat never reads, and Claude Code's own sign-in cannot open a browser in a
session Kiro Crew starts. A card Crew's sign-in serves (`crew_oauth.owns`) carries
`crewHeld` and never the flag; on KAS a DCR card keeps `signInInChat` as before. The page
states it without a word of its own: behind the icon beside Connect, and for a
connected card as the panel's "In chats" fact, since there it is a fact about the
current state. The copy
uses no backend name, no issue number and no remedy, in user terms: the tip
says Connect still finishes and the sign-in is saved for chats that support it,
while some chats cannot use this kind of sign-in yet; the row line says it is saved
for chats that support it and some chats cannot use it yet. A Kiro CLI pick can itself load as KAS (the
v3 relay), so naming a switch would point at a route that does not help.
An unreadable config makes no
claim.

While `agent.acp_backend` is KAS (`chat_backend_is_kas`), every other connected row
whose grant no KAS chat reads from the vault carries `signInInChat`: a grant a
kiro-cli mint wrote, not a Connect on the KAS engine. It is real for
Kiro CLI chats, and a KAS chat signs in on its own once the user's message names the
server (`acp-client.md`). A row whose grant the KAS vault holds gets no line: KAS
chats read it. The vault counts only at the url of the entry a KAS chat mounts,
and only for an entry the engine is sent bare (`mint_kas.kas_chat_sign_in_urls`:
the main spec's entry, or the registry url while the spec holds none). An entry
with headers reaches the engine through Crew's stdio bridge, which forwards those
headers and never reads the vault, so vault tokens make it no Connected verdict,
and it carries the line only when kiro-cli's pair makes it Connected. The card
shows it in the same "In chats" line, or inside the shared-grant tip:
"Chats sign in separately: type <slug> in a chat once." Like the
`backendLacksOauth` copy it names no harness: the line shows only while chats run on
KAS, so the reader need not know which harness they have. Kiro CLI chats and an
unreadable config get no line. Off KAS the card's verdict does not read the vault
(`status._grant_presence_maps`), since no other chat does: a grant only the vault
holds reads not connected, and Connect signs in on kiro-cli. The MCP Servers row
still reads it as Signed in, because its probe counts both stores on every backend.
A `connection.connect` change card records which grant it saw by the same rule
(`change_cards_readers._connection_grant_fingerprint`): kiro-cli's token stat, and while
the card's verdict reads the vault, the digest of the vault's tokens entry at that url
(`mcp_grant_kas.kas_grant_fingerprint`, ciphertext only, never decrypted), so a new
sign-in in either store reads as a different grant.

**The gateway raises that card itself when a Crew-held sign-in stops working**
(`dashboard/connect_card_raise.py`, RFC `rfc-crew-oauth-sign-in-redesign` §7.3). When the
Connection proxy refuses a `tools/call` with `needs_auth` (no usable token, or the
provider answered 401 to a fresh one), it remembers the stored grant's vault revision as
dead and proposes `connection.connect` for that slug in the calling session's chat,
through `propose_in_slot`. Only a turn the person sent in the dashboard gets one, by the
card route's own admission (`dashboard_user_turn_slot`): a sub-agent, a cron or workflow
slot, an app's session, a channel turn and a turn the person did not send raise none.
A chat keeps one open card per provider: while one waits, a second refusal proposes
nothing and does not redraw it. A refused `initialize` or `tools/list` raises no card.
The refusal text gains "A Connect card is shown to the user." only when a card is in
the chat. While the stored revision is the dead one, the card reads `needs_auth` and
offers "Reconnect <slug>" instead of refusing `no_change`; a new sign-in writes a new
revision. The record is saved under `connections/refused-grants/` in the data home, one empty file
per refused revision, so a restart keeps it.

A row whose sign-in Crew holds (`dashboard.feature_previews.crew_oauth` while chats run
on a bridged harness, `ACP_BACKENDS_CREW_OAUTH_BRIDGE`) carries
`crewHeld` instead, and the card offers no Test: Test enumerates through Kiro
CLI's grant, which a Crew-held sign-in does not create, and the endpoint refuses
it with 409 `crew_oauth_test_unsupported`. A row whose Connect saves its sign-in for
KAS chats (the KAS route above with sign-in persistence on, `mint_kas.kas_sign_in_routes`
over the main spec) carries `crewHeld` too, for the same reason: that Connect saves the sign-in in
Crew's grant vault and writes no Kiro CLI grant. The endpoint refuses its Test
with 409 `kas_sign_in_test_unsupported`.

The card follows the chat backend; the bridge follows each session. A session on
a bridged harness reaches the Connection through the gateway bridge whatever the
chat backend is (`crew_oauth.routed_slug(..., backend)`: the KAS projection, and
`kas_env_launch.bridge_array` on the claude `session/new` array), and a
kiro-cli session never does. Under kiro-cli chats the card offers only the native
Connect, so such a session is bridged only once Crew already holds the pair
(`crew_oauth.holds_grant`); a warm-pool process is projected with no session key,
so chats skip the pool while they would be bridged (`bypass_crew_oauth_bridge`). The proxy re-checks the flag alone
(`crew_oauth.custody_on`). An allow-always answer on a bridged tool goes to the
harness as allow-once, since the proxy refuses a call no approval was minted for. The answer is always an option id
the frame offered: KAS asks a bridged call through an explicit `ask` rule, which offers no allow-always, so its one
allow id (`accept`) is sent; an id the frame never offered reads to KAS as a refusal (`once_for_always`). A frame that
offered allow-always alone is answered with the canonical allow-once instead (`RECORDED_ALWAYS_ONLY`). On every
approval, a canonical `allow_once` / `allow_always` that no recorded id replaced is sent as the id the frame offered
for that kind (claude-agent-acp's `allow-once`), since that adapter refuses an id it never offered
(`offered_allow_id`, see the ACP client spec). A KAS Tool Search
call arrives as `{"tool_id", "arguments"}`, and its approval binds only the inner `arguments`, which are what the bridge
forwards (`crew_oauth_proxy._call_arguments`). That happens only when `tool_id` names this exact server and tool, as
`<server>::<tool>` or as the resource-v2 loader's `tool::<server>::<tool>` (`session_directive.deferred_tool_ids`). Any
other envelope binds its whole shape, which no forwarded call matches. The agent spec keeps the provider's client
secret unless chats run on KAS or no kiro-cli session can start
(`crew_oauth.strips_spec_secret`). goose names the server in
`_meta.goose.toolCall`, and its `rawInput` is the arguments it sends. DeepSeek
names an MCP tool only by the name it registers and dispatches by, the `tool_call`
title; `permission_requests.bridged_title_identity` splits it for a Crew-owned
Connection only, when exactly one placed server fits, into
`AcpEvent.connection_mcp_identity`, which only the proxy's approval reads. In a chat
that shares its process, the session's own harness state says which servers it was
sent: `HarnessAdapter.placed_mcp_servers`, which every harness with
`per_session_state` answers, so a Connection's tool works there as in a chat with a
process of its own (`test/test_shared_session_mcp_servers.py`). OpenCode
stays on the native path: its permission request carries `rawInput` `{}` and the
call's arguments arrive only after the answer, so no approval can bind them.
codex, copilot, pi and strands are bridged too. Their child runs under a credential
mask that withholds `kas-mcp-launch`, so bridge snapshots live in their own leaf,
`crew-oauth-bridge` (slug, port, per-bridge token; no vendor credential), which that
child may read. A wrong bridge token, one that is not valid UTF-8 included, is an
audited 403 `bridge_unregistered`. codex's `{server, tool, arguments}` raw input is unwrapped, and the
proxy strips `annotations` from `tools/list` so a `readOnlyHint` tool still asks.
On every harness the proxy also leaves the MCP Apps extension
(`io.modelcontextprotocol/ui`) out of the `initialize` it forwards
(`crew_oauth_proxy.without_ui_extension`): it refuses `resources/read`, so a
Connection's `ui://` view cannot be read, and a view's own call carries no approval.
A vendor told the client renders apps can answer a call with a form only the host
shows and never make the call: GitHub's `issue_write` does so for an issue's create.
Told nothing, it runs the call behind the permission card. pi
gets the Connection in its handoff file (a same-named server in pi's own
`mcp.json` is refused and reported by the gate extension's registration receipt);
its approval binds the server and tool Crew's gate extension names from
its registration table (`AcpEvent.connection_mcp_identity`).

Its Connect (`crew_oauth.start_mint_row`) runs the consent link through the
banner gate (`security.oauth_url_contains_credential`) before the row shows it,
and fails the row `mint_url_rejected` when the gate refuses. The gate reads the
link with `state` and the PKCE challenge held at one fixed value: both are the
process's own random draws, and read as drawn a credential pattern could match
one by chance and fail an ordinary Connect. The operator's client ID and the
registry's redirect are read as they are, so a credential in the client ID still
fails the row.

Crew can hold GitHub, Asana, the six Google slugs and Slack (`crew_oauth.SUPPORTED_SLUGS`,
one data entry each in `_ENDPOINTS`). Each slug keeps its own grant. Disconnect
revokes upstream and deletes the vault entry, except a Google card while another
Google card still holds a pair on the same account and from a client of the same
Cloud project. The account is the id_token `sub` (Google's consent adds `openid`),
stored as the pair's `account`; the issuing client id is stored with each pair and
compared by its leading project number. Google's revoke ends the whole grant
across that project's clients, so that card deletes only its own entry and the
last such Google card to disconnect revokes. GitHub and Asana revoke as a client,
so their revoke is sent only when the pair's stored issuing client is the one
configured now. After the OAuth App is replaced, Disconnect deletes the old pair,
sends nothing and answers `revoked: false`; the owner ends the old grant at the vendor.
A pair stored without its client is revoked with the client configured now.

Slack is a confidential client like the others (`auth.confidential` true): the
code swap and refresh post `client_id`, `client_secret` and the PKCE verifier
(`client_secret_post`, the one method Slack's authorization-server metadata lists;
Slack's MCP docs ask for both). Its app keeps PKCE on only because Slack accepts a
plain-http `localhost` redirect from a PKCE app alone. Slack answers errors as a
200 with `{"ok": false, "error": ...}`; `invalid_refresh_token` asks the user to
reconnect. Its refresh tokens rotate and are single-use, which the
commit-before-use refresh already handles. Disconnect revokes the access token
with `auth.revoke` and reads `revoked` from the body. Slack revokes only a live
access token (its access tokens last 12 hours), so a held one that is expiring is
renewed once first and the fresh pair is revoked; a failed renewal still revokes
the held token. Slack has no endpoint that
revokes a refresh token, so that token lives on upstream until Slack's 30-day
expiry, and the card's revoke page ends the whole grant. Crew's own sign-in takes
Slack's client from Settings → Connections & MCP only, and reads it from the vault.

**Slack's client is never written into a file.** Unlike the eight projected
providers, Slack is exempt from projection (`oauth_clients.keeps_user_client`).
No file holds the operator's Slack Client ID or Client Secret outside
`config.json` (the public Client ID) and the vault (the secret): not
`kirocrew.json` or any other spec in the Kiro agents folder, not a
`kirocrew-mint-slack-*.json` a Connect starts on, not the warm sign-in helper's
specs under `<data home>/run/connections-warm/`, and not any `mcp.json`. Three
places keep that true: the rebuild returns a `slack` entry untouched
(`default_spec_commit._apply_operator_oauth_client`), the warm helper leaves Slack
out of its roster (`warm.warm_spec_providers`), and the mint route refuses Slack
with 409 `crew_sign_in_required` unless Crew's own sign-in serves it
(`api_connections_mint`, `crew_oauth.owns`), so no kiro-cli Connect starts for it.
Every client on a `slack` entry is therefore one the user wrote, and the scope
copy and the scrub that runs when the OAuth Apps record changes treat the entry as
they treat any server that is not a pre-registered provider: nothing is stripped
and nothing is rewritten (`oauth_clients.projected_provider_for_server`).
`test_crew_oauth_slack.py` scans every file under a scratch data home and agents
folder for the operator's client after the rebuild, the warm write, the cold spec
write and a scope copy.

So the Slack card connects only where Crew does the sign-in: the `crew_oauth`
preview on and a bridged chat backend. Otherwise the status row carries
`needsCrewSignIn` (`status._crew_sign_in_off_slugs`) and Connect opens the setup
dialog, whose first two steps each open one setting: the preview, and the chat harness
(**Settings → Agent Harness**). The dialog never changes
either setting itself. **Sign in** reads the row again and starts the sign-in only when the
gateway now offers it; while it does not, both steps are marked as still to do, because
the row does not say which of the two is missing, and nothing is opened. When its OAuth
app is saved, the MCP Servers row uses the same eligibility check and carries
`connectionNeedsCrewSignIn`, unless the row sends its own credential header and so
signs in by itself. The row shows a link to that switch only where its sign-in
controls would be (Sign in, and the retry on a failed or previously signed-in row);
its probe error, the rejected-header guidance and its tool list stay as they are.
When the
preview is on but Crew's sign-in does not serve the configured `slack` entry
(`crew_oauth.owns` is False: the entry sends its own credential header or points
at another url, so the mint answers `crew_sign_in_required`), the status row
carries `crewSignInNotOwned` (`status._crew_sign_in_not_owned_slugs`) instead:
the card offers no Connect and no setup, says in one line that the server
listed in MCP Servers handles its own sign-in, links to MCP Servers, and the MCP Servers row keeps its
own sign-in path. A url that differs only by a trailing slash or letter case
(`status.card_url`, as `normalizedUrl` in `registry.ts`) is the card's row and keeps
Connect, which writes the registry url onto the entry before minting.
Both wordings drop away once a grant is held, but the mint refuses either way, so
the status row also carries `crewMintRefused` (`"sign_in_off"` or `"not_owned"`)
whether or not a grant is held. `"not_owned"` also rides the row of the owner's
own recorded entry at the registry url exactly, which the card yields to
(`status._owner_yielded_slugs`, through `crew_oauth._left_to_owner`): Connect
would leave it the owner's, so the mint refuses it too. That row keeps its
setup, because saving an OAuth app takes the slug back for the card.
While it is `"not_owned"` the menu's Reconnect is off, and while it is
`"sign_in_off"` a sign-in goes through the dialog's first two steps; a held grant keeps
Connected and Disconnect. The MCP Servers row offers no Sign in for a `slack`
row that sends headers of its own, because the mint refuses that entry too; it
links to the card instead. A Kiro CLI
session signs in to Slack with the client in its own `slack` entry; the card
serving Kiro CLI is tracked in #35949.

While no OAuth Apps record
resolves for a provider that keeps the user's client (Slack), the MCP table marks its row `connectionUnconfigured`
(`mcp_probe._annotate_unconfigured_connection`) and the MCP Servers table does not
send its sign-in to the card (`connectionProviderForServer`): the row keeps its own
chat guidance instead of a Sign in that could only answer `client_not_configured`.
A marked row whose chat sign-in cannot start also carries `connectionNeedsApp`:
the entry names no client of its own, or Crew's sign-in serves the entry
(`crew_oauth.routed_slug`) and has no client to present. The table then names the
missing OAuth app and links to the Connections page instead of sending the user
to chat.
The Connections card still owns the row (`serverForConnection`), so a grant held
from before the record was removed still shows Connected with Disconnect. The
client the user wrote signs in from chat on Kiro CLI, and on any backend while
the `crew_oauth` preview is off. With the preview on and a bridged chat backend, a
session's `slack` entry at Slack's URL goes to the card's slug whether or not a
record resolves (`crew_oauth.routed_slug`), with one exception. While the card has
neither an OAuth Apps record nor a grant under its slug
(`owner_servers.card_yields`), a `slack` server the owner added and recorded
(`owner_servers.is_owner_server`) behaves as it did before the card existed: its
row keeps the in-place Sign in (`is_signable_name`, `ownerSignIn`), that sign-in
goes to Crew when the preview is on (`crew_oauth.signs_in_custom`), and a session
reads the grant under the owner key (`crew_oauth._left_to_owner`). Saving a Slack
app, or a grant under the slug, ends it: the card owns the entry, and a grant under
the owner key is not read again. The save that ends it deletes the grant
(revoked where the server advertises a revocation endpoint) of each recorded
server named for the slug, in any letter case, that loses
its sign-in (`owner_servers.taken_by_card`, `is_signable_name`,
`crew_oauth.forget_owner_grants`), judged on what is stored after the save. An
entry the owner did not record never reaches
that path. For every other name the gateway
still refuses to mint for a registry slug by server
name (`owner_servers.is_signable_name`), so the mark opens no sign-in path.
The card and the mark match a row by slug and by the registry URL without regard
to a trailing slash or letter case, so the card owns such a row and its Connect
writes the registry URL onto it before the sign-in starts. Binding the operator's
client (`oauth_clients.provider_for_server`) and routing a sign-in to Crew
(`crew_oauth.routed_slug`) take the exact registry URL only.

Crew can also hold the seven visible DCR cards (Atlassian, Notion, Linear, Stripe,
Vercel, GitLab, TickTick: `crew_oauth.DCR_SLUGS`), with no operator client
(`connections/crew_oauth_dcr.py`). Each Connect discovers the card's endpoints
from its `mcp_url` (401 challenge, then RFC 9728 and RFC 8414 documents), refuses
an issuer other than the committed `l0_expectations.authorization_server`
(`issuer_changed`), an AS without S256 or a `registration_endpoint`, and never
guesses an endpoint. Crew registers its own client (`client_name` "Kiro Crew",
or the entry's `dcr_client_name`) once per card in the vault entry
`CONNECTIONS_<SLUG>_OAUTH_CLIENT`, with the token auth method the AS lists
(`none` first), and registers again when the redirect or issuer differs, the
secret has expired, the entry does not decrypt (a vault key that opens no entry
raises instead, and nothing is written), after `invalid_client` (the card then
asks to reconnect), or when a sign-in opened with the stored client got no answer
on its callback in this gateway run (`crew_oauth_dcr.sign_in_opened`: one mark per
key, for the stored client only, set once the mint row shows the link, cleared by
any answer for that sign-in's `state` (`sign_in_answered`; the answer of a staged
or owner-supplied client clears nothing, even under the same id) or when the
client is replaced). A server that refuses the client's redirect shows its own
error page and never calls back, so the next Connect registers a new client
instead of failing the same way. That client is staged (`Plan.staged`), on a card
as on an owner-added server: the stored client and the pair it issued stay until
the new client's code swap succeeds, which writes both in one vault write
(`keep_client`). When the server refuses that new registration (a 429, for
example) and the stored client is still usable, the Connect reuses the stored
client.
Every authorize, token and refresh call sends `resource`; `offline_access` is
asked for when listed; the callback's `iss` is checked (one that does not parse
is a mismatch). A pre-registered provider's callback `iss` is checked the same way when its
`crew_oauth._ENDPOINTS` entry carries the vendor's published `issuer` (Google only: its metadata states that the response carries `iss`); a
callback without `iss` is refused, and an entry with no `issuer` (GitHub, Asana, Slack) is not checked.
All DCR card sign-ins share
the loopback port `registry.DCR_CALLBACK_PORT` (48100, which no pre-registered
entry may use) and `state` picks the pending sign-in. A loopback callback bind that
fails, this shared one (`crew_oauth_dcr.listen`) or a consent's own port
(`SignIn._bind`), logs one warning with the provider slug, the port and the OS
`errno` (10013, WSAEACCES, or 13, EACCES: the OS refused the port, as a Windows
excluded range does; 10048: another
program holds it), then fails with `callback_port_busy` either way. A consent's own
port listens on `127.0.0.1`; when its redirect names `localhost` (the Slack card, or an
owner's `oauth.redirectUri`) it holds `[::1]` on the same port as well, because a
client may try that address first. A taken `[::1]` port fails the sign-in with
`callback_port_busy` and frees `127.0.0.1`; a host with no IPv6 loopback
(`EADDRNOTAVAIL`, `EAFNOSUPPORT`, `EPROTONOSUPPORT`, or a resolver error) keeps
`127.0.0.1` alone. Each `callback_port_busy` failure carries the port that would not
bind; the failed mint row keeps it as `port`, which the `GET /api/connections/mint`
payload and the status feed's `mintFailurePort` pass on, so the Connections card names
the port. A gateway with a public
HTTPS `dashboard.url` (never the request's `Host`) registers
`https://<that host>/api/connections/oauth/callback` instead, so a pod's browser lands back on the gateway with no paste
(`crew_oauth_dcr.gateway_callback`). A `dashboard.url` with a sub-path (a proxy that
publishes the dashboard at `https://<host>/<prefix>` and strips the prefix,
`dashboard_path_prefix`) puts the prefix in front of that path, the same rule the refresh
cookie's path follows. That route answers `GET` only, without a
dashboard token (`token_auth_paths.CREW_OAUTH_CALLBACK_PATH`): a `state` matching
a pending sign-in (constant-time) is the only admission, each `state` answers
once and is gone after `SIGN_IN_TTL_SECS` (600 s), and the answer is a fixed
HTML page with `Cache-Control: no-store` and `Referrer-Policy: no-referrer` that
echoes no input. Each hit is SEL-audited (`connections_crew_oauth_callback`).
Both loopback listeners (the shared port and a consent's own port) answer with
the same titled page (`crew_oauth_dcr.titled_page`), so the tab reads the same
wherever the vendor sends the browser back.
A callback that carries an `error`, or no `code`, is a refusal, even beside a
code: `crew_oauth.callback_refusal` maps the `error` value onto the closed RFC
6749 §4.1.2.1 set (`callback_access_denied`, `callback_invalid_request`,
`callback_unauthorized_client`, `callback_unsupported_response_type`,
`callback_invalid_scope`, `callback_server_error`,
`callback_temporarily_unavailable`), and any other value or none onto
`callback_refused`. The mint row's reason is that code (`crew_oauth_<code>`),
and nothing the vendor wrote (`error`, `error_description`, `error_uri`) reaches
the row, the audit, a log line or the page. `access_denied` covers both a user
who declined and an organization policy that blocks the client, so the card's
copy names both. Every listener (the shared loopback, a pre-registered card's
own port, the public route) answers through the same `SignIn._callback`.
A callback with a usable code holds its page until `SignIn.finish` settles: it
says "Signed in" only once the code swap and the vault write landed, says the
sign-in did not finish when either failed or the sign-in was shut down, and
after `_CALLBACK_PAGE_WAIT_SECS` (45 s) points the user back to Kiro Crew for
the result. Each page is a fixed string. The dashboard's return-address relay
waits `_CALLBACK_STATUS_TIMEOUT_SECS` for the status line, longer than that
hold, so a slow swap is not reported as an unreachable callback. Both waits
live in `connections/callback_timing.py`, so the relay never loads `crew_oauth`.

A registry entry with an `org_admin_guide` (a `<file>.md#<anchor>` docs
section, DCR entries only; Atlassian today) gets `signInRedirect` on its
`/api/connections/status` row, so a user can hand the address to an org admin
who allowlists redirects: `{"exact": crew_oauth_dcr.redirect_uri()}` when
Crew's sign-in serves the card (`crew_oauth.owns`, the check Connect makes, and
the same call `prepare` registers with), else `{"anyPort": ["http://127.0.0.1",
"http://localhost"]}` (`registry.REDIRECT_HOSTS`), because then Kiro CLI or the
KAS engine runs the sign-in on a loopback listener of its own and Crew does not
choose its port. The card shows it behind the icon beside Connect, each value with
its own copy button, together with a link to the guide; that bubble is a non-modal dialog the icon's Tab moves
into, and its height is capped to the room beside the icon with scrolling
inside. A refused sign-in whose code an admin's policy can cause
(`access_denied`, `unauthorized_client`, `invalid_scope`) has its own line and
links the guide; every other code reads as the generic `callback_refused` line.
Moving between the loopback and the public redirect re-registers, by the
redirect rule above. After a sign-in, KAS's own
grant for that URL (deleted by name) and kiro-cli's files go when the census
over the open projects finds no other entry naming that URL. Disconnect revokes with RFC 7009 when the AS
advertises a `revocation_endpoint`, else deletes locally (`upstreamRevoked:
false`), and keeps the registered client. TickTick issues no refresh token (a
180-day access token) and its advertised `revocation_endpoint` is the token URL,
which answers 401: its pair is served up to its recorded expiry (no refresh skew),
then dropped with `needs_auth` so the card offers Connect again, and Disconnect
deletes locally, leaving the card's manual revoke link.

Crew can also hold an **owner-added remote server** (no card): an entry the
owner recorded from the dashboard (`connections/owner_servers.py`, sealed
`config.json`), at that exact url, under a name that is not a registry slug, at
a url that is no Crew-owned card's `mcp_url` (`crew_oauth._is_registry_url`:
a card in `SUPPORTED_SLUGS` keeps that url's custody; an unowned card's url, such
as Sentry's, takes this path; a card that yields, `owner_servers.card_yields`,
is the one exception to both, see the Slack paragraph above; and on a card that
keeps the user's own client, Slack, an entry the owner recorded at that exact url
under a name other than the slug itself (a letter-case variant included) stays
on this path after a Slack app is saved, `crew_oauth._card_claims` and
`owner_servers.is_signable_name`, because that card routes the exact slug only
and refusing the url would leave the entry on neither path), not legacy
`type: "sse"`, with no credential
header. With the preview on a bridged chat backend, the MCP Servers page's Sign
in runs Crew's sign-in (`dashboard/handlers/connections_custom_oauth.py`,
`crew_oauth.signs_in_custom`). Its grant is keyed by name AND url
(`crew_oauth.custom_key`: `custom-<sha256[:20]>`, vault entries
`CONNECTIONS_CUSTOM_<KEY>_OAUTH_TOKENS` / `_CLIENT`), and a session bridges the
entry only while that grant is held (`crew_oauth._custom_slug`). Once the owner
record stops naming that url (the server is removed, re-pointed or turned local:
`owner_servers.replaced_urls`), the grant goes as a Disconnect would, revoked
where the server advertises a revocation endpoint, and its client with it
(`crew_oauth.forget_owner_grants`). Best effort, after the record write: the
cleanup that fails is logged and never fails the change. Discovery runs
from the url without its query (`crew_oauth_dcr.prepare_custom`), which is also
the `resource` and the audited url. Unlike a card it **commits no issuer**: it
follows the one the url advertises, because the url is the owner's sealed record;
`iss` is still checked. The client is the entry's `oauth.clientId` (public, or
confidential with `clientSecret`), else Crew's own by DCR; the scopes are the
entry's own (`kiro_entry_scopes`) ahead of a challenge's. Either client (the
owner's, or one Crew just registered) is stored only with the pair it issued, in
one vault write
(`crew_oauth_dcr.keep_client`, `SecretVault.set_many_sync`), and `invalid_client`
forgets only the stored client. An owner loopback `redirectUri`
(`http://localhost|127.0.0.1:<port>/<path>`) gets its own listener for that one
consent (`crew_oauth_dcr.own_listener`); without one the shared 48100 port or the
gateway route above serves it, and any other redirect is refused. The consent
link passes the banner gate because the sign-in records exactly the
`authorization_endpoint` its discovery found (`record_discovered_oauth_endpoint`).
A registry card's sign-in also asks for the scopes its own `mcp.json` entry names
(`crew_oauth_entry.entry_scopes`: same slug and endpoint, the endpoint from the next
file when Kiro Crew's own entry names none), exactly those plus the provider's
`extra_scopes` and a listed `offline_access`. An entry that names none, holds the card's
`recommended_scopes`, or holds the old Atlassian list its endpoint refuses
(`_RETIRED_CARD_SCOPES`) asks for what the card asks for. A DCR client registered for
other scopes is not reused: a new one is staged, and the working client and pair stay
until its sign-in succeeds. A server that refuses the new registration ends the
attempt, unless nothing says which scopes the old client has (one registered for no
entry list records none): that client is then asked once more. A config file that
cannot be read and outranks the entry ends the attempt only when it may hold the entry that counts: it has an entry for
the server or does not open (`_damaged_entry`), or it is cut short and the agent config
chats last got asks for something else. The row then names the file
(`config_unreadable`, `config_file`); any other damaged file changes nothing.
After the first grant, live providers that apply an MCP change at their next turn
are marked so they re-project with the bridge.

**What the user sees.** `get_visible_providers` shows a pre-registered entry
regardless of `launch_gate_passed` (vendor approval still hides), because until
a client exists the card is an instruction, not an offer: `/api/connections/status`
marks the row `needsClientConfig` (only while no grant is held), and the icon beside
**Connect** says "Needs a one-time setup." Its **Connect** opens the setup dialog instead of a sign-in: what
to create at the provider, the values its form asks for, then the Client ID and the
Client secret (write-only, vault-backed). **Save and sign in** opens the browser tab
inside the press, saves the pair, and starts the sign-in only when the save worked; a
failed save keeps the dialog with what was typed and closes the blank tab. A dialog
closed with unsaved input gives it back when it is opened again, for as long as the
page is open, with the Google products a save missed still in it; one nobody typed in
shows what is stored now. A Connect that still reaches the mint route (a stale tab, the agent's
connect card) gets 409 `client_not_configured`, whose text names each half still
missing (`Client ID`, `Client secret`).
GitHub has two more ways in. When the row of `GET /api/connections/oauth-clients` says
`source: "registry"`, the client is the app Kiro Crew ships: Connect signs in at once
and the card offers no keys to change. When the status row says
`accessTokenSupported`, the dialog also takes an access token, which goes in the body
of one request and is never shown, logged or handed to a chat. Where Connect signs in
at once, the card has **Use an access token** beside it. A connection made with one reads
`authKind: "token"`, and its menu offers **Change token** in place of Reconnect and
Change keys. When the provider refuses the token, **Change token** is also the button
that repairs the card, and the details show it once.
With `connections_ui: false` the cards are gone and the OAuth app forms stay on the
page (`OAuthAppPanel`), because a stored client must stay viewable and removable.
The routes behind it are
`GET /api/connections/oauth-clients` (any dashboard user; no secret value) and
owner-only `PUT` / `DELETE /api/connections/oauth-clients/{slug}`. The launch
gate keeps governing the entry's quality claims: a configured GitHub still runs
the normal first-connect (`not-verified`) flow, and `launch_gate_passed` flips
only after the manual L2 walk with an operator-registered app.

**Creating the app from the card.** When the gateway can generate a
pre-registered card's OAuth app, owner-only
`GET /api/connections/app-manifests` answers `{slug: {create_url, manifest}}`
(handlers/connections_app_manifest.py). Only Slack has a generator: the
`slack_manifest.deep_link()` link and its payload, for this install's alias and
Slack Code switches plus `slack_mcp`, so one app serves the channel bot and the
card. The dialog's create step is then **Open Slack** (the filled-in link, https only,
new tab) and **Copy manifest**, with one line on what to press there. A refused route
(403, not the owner) leaves the plain values to copy, and any other failure says so
above them.

**Runbooks.** One per provider under `docs/guides/oauth-app-registration/`
(index in its `README.md`): console, app type, scopes, the exact redirect URI,
review or publishing requirements, and where the result goes. Registering the
app is the operator's action; the tree only ships the instructions. Microsoft
365 has a runbook and no entry — there is no fixed public endpoint to probe.

## Access token instead of a sign-in

A registry entry with `"access_token_supported": true` (GitHub today) names a provider
whose MCP server takes a token the user made on its site as
`Authorization: Bearer <token>`. Its card can then be connected without any OAuth app.
The card's link opens GitHub's form for a new token with the name and the permissions
filled in (contents, issues and pull requests: write; metadata: read). The person picks
the repositories there; the link sets no expiry, so GitHub's own default applies.
`connections/access_token.py` owns the rules, `handlers/connections_access_token.py` the
two owner-only routes.

`POST /api/connections/{slug}/access-token` with `{"token": …}` checks, in this order,
that the caller is the owner, the provider takes a token, the value can be a Bearer
token (RFC 6750 `b64token`), the governance `mcp` install rule allows the slug
(`extension_governance.extension_install_denied`), and no other server holds the name.
Then it asks the provider: one MCP `initialize` at the registry url, with no redirect
followed, so the token goes to that address only. Nothing is stored before a 200. A save
puts the token in the vault, writes the entry, cancels a sign-in still waiting for the
card, and rebuilds the agent spec; a failed entry write puts the vault back as it was.
`DELETE` removes the token, and the entry while it still refers to the token, and the
open chats let go of it at their next message; repeating it is fine. Neither
goes while `mcp.json` cannot be read or the entry could not be removed from it, since the
entry could still need the token. It does not ask the governance rule, so a card can always be taken down.

| `code` | Status | When |
|---|---|---|
| `invalid_token` | 400 | not a token by shape, or the provider answered 401, 403 or `error="invalid_token"` |
| `unreachable` | 502 | no answer, or one that says nothing about the token (429, 5xx, a redirect) |
| `not_supported` | 400 | the provider takes no token |
| `blocked_by_policy` | 403 | the governance rule refuses the server |
| `entry_conflict` | 409 | a server of that name exists at another address, or in a file Kiro Crew does not own |
| `save_failed` | 500 | the vault or `mcp.json` could not be written |

An unknown slug is `unknown_provider` and a body that is not JSON `invalid_body`, both
400, as on the other routes here.

**Custody.** The vault entry `CONNECTIONS_<SLUG>_ACCESS_TOKEN` is the only copy Kiro Crew
edits. The `mcp.json` entry holds `Bearer secret://CONNECTIONS_<SLUG>_ACCESS_TOKEN`. A
`secret://` reference in a remote server's headers is otherwise not resolved, and this
one resolves only for the server named by the slug, at the registry's url, in the
`Authorization` header, with exactly that value (`resolve_headers`), so an edited entry can neither send the token elsewhere
nor name another secret. Three readers resolve it: the agent-spec rebuild
(`_apply_operator_oauth_client`, which then writes no OAuth client); a session whose
servers Kiro Crew starts or hands over itself (`session_mcp_servers`, the KAS
projection), since a Bot's own agent file holds a copy of the entry with the reference in
it; and the `/api/mcp` probe, which also adds the token to what it redacts. The spec is a
projection that holds the plaintext at `0o600`, the footing the client secret above
already has. A copy taken from the rendered spec into another config file goes back to
the reference (`unproject_entry`). `GET /api/agent/config` reads that spec, so it shows
the reference (`mask_spec`), and its `PUT` fills the token in again (`fill_spec`). The
token is in no response, log line, audit row or error text. A custom agent file that
kiro-cli reads by itself is not filled in: a copy there keeps the reference and does not
sign in. For the same reason `POST /api/mcp/apply` refuses to add the server to a shared
config file (`409 mcp_server_token_not_shared`, before any write): another program would
send the reference as the token. The
Secrets routes list it and refuse to change it (`managed_by_connections`). Disconnect,
`DELETE` and an uninstall of the server remove it; it stays valid at the provider until
the user revokes it there.

## The shared control-plane seam (W01)

`connections/control_plane/` is the single, shared, typed seam every provider
stream (`W02`..`W14`) dispatches a connector operation through. It exists so the
vocabulary a downstream manifest entry declares (`operation_kind`, `effect`,
`service_id`, its auth mode) and the vocabulary a runtime dispatch switches on
are ONE set of constants, defined once, instead of each stream re-deriving its
own and drifting. It is pure types with zero IO: descriptors and envelopes, no
client, no token, no network.

Four typed pieces, in the `TypedDict` + module-level schema-version shape the
rest of this subsystem uses (`l0_probe.ProbeResult`, `l1_smoke.SmokeResult`,
`status.ConnectionStatus`):

| Module | Carries |
|---|---|
| `operation.py` | `OperationDescriptor` — what an operation *is*: `operation_id`, `service_id`, `operation_kind`, `effect`, and `credential_modes`. THREE enums — `operation_kind` / `effect` / `service_id` — are copied VERBATIM from the closed sets in [connector-capability-manifest.md](connector-capability-manifest.md); that spec owns them, and this seam neither invents a value nor drops one. `credential_modes` is not a new axis: it IS the manifest's per-operation `auth_modes` array, named as the shared `CredentialMode` set. It is PLURAL — the *set of modes the operation permits* — because the manifest defines `auth_modes` as an array and a real operation (W02's GitHub `get_rate_limit`) supports OAuth + PAT + service-to-service. |
| `context.py` | `OperationContext` — the per-call references: `binding_ref`, `tenant_ref`, `subject_ref`, `deadline`, plus `credential_mode` (singular). No field is a credential VALUE; `binding_ref`/`tenant_ref`/`subject_ref` are references, `deadline` is an absolute POSIX-seconds UTC cutoff, and `credential_mode` is the single SELECTED mode identifier for this call (a mode *type*, never a token), chosen from — and never outside — the descriptor's declared `credential_modes` set. |
| `result.py` | `OperationResult` — the outcome envelope: `status` (`ok` / `partial`) and `next_cursor` (an opaque continuation token, or `None` when complete). `next_cursor` is deliberately opaque: the manifest declares each operation's own `pagination` contract, and the envelope only says "resume here, or you are done". |
| `errors.py` | `OperationError` — the RUN-01 typed error taxonomy: a twelve-value closed set (`auth`, `scope`, `consent`, `not_found`, `forbidden`, `quota`, `throttle`, `conflict`, `input`, `temporary`, `partial`, `ambiguous`) copied verbatim from the manifest, plus `detail`. |

**`detail` reuses the subsystem's redaction discipline, opening no new
channel.** A typed error's `detail` can reflect provider-returned text, so it
goes through the SAME redact-then-truncate discipline as
`l1_smoke._redacted_detail`, capped at the same 200 characters. `redacted_detail`
(and the `operation_error` constructor that calls it) delegate to
`kiro_crew.security.redact_and_truncate`, which runs the site-wide credential /
exfiltration-URL scanners over the whole string BEFORE the slice — truncating
first would bisect a credential straddling the boundary and leak the prefix past
the regex. There is no un-redacted path onto `detail`.

### Two orthogonal axes, the same word in this repo, kept apart on purpose

Two independent questions wear the word "mode" in this subsystem today, and this
seam pins the distinction so a later leaf cannot quietly collapse them:

- **Axis A — registration mode** answers *where the OAuth client came from*:
  `dcr` (dynamic client registration) or `preregistered` (an app an operator
  registered in the vendor console). It lives in `registry.AuthConfig` and is
  read through `auth_mode()` / `is_preregistered()`. **W01 changes none of it.**
- **Axis B — credential mode** answers *what credential this operation
  authenticates its call with*: `oauth_user`, `fine_grained_pat`, or
  `service_to_service`. This IS the manifest's per-operation `auth_modes` axis,
  named as the shared `CredentialMode` set. The operation descriptor declares a
  SET of them (`credential_modes`, plural, on `control_plane/operation.py`); the
  single mode a given invocation uses lives on the per-call `OperationContext`
  (`credential_mode`, singular).

**The two combine freely and neither is derived from the other.** The manifest
already states the general form of this rule — *"an account type never stands in
for an auth mode"* — and registration mode standing in for credential mode is
the same category error. A `preregistered` client (Axis A) can still
authenticate a given operation as `oauth_user` OR `service_to_service` (Axis B);
a `dcr` client says nothing about which credential a particular operation uses.
Any code that inferred one axis from the other would reintroduce exactly the
collapse the manifest's two-axis design exists to prevent, so a dispatch reads
`credential_modes` off the operation descriptor directly and never computes it
from a provider's registration mode.

### Descriptor declares, policy narrows — one source of truth for the mode set

`credential_modes` on the descriptor is the OUTER bound of which credential
modes an operation permits, and it is the single source of truth for that set.
A governance policy — for example W05/L05's `permit_operation` / `PermittedModes`
— may **narrow** which of the declared modes are permitted in a given context,
but MUST NOT permit a mode the descriptor did not declare: a mode absent from
`credential_modes` is refused even if a registry or account would otherwise
allow it. The per-call `OperationContext.credential_mode` is likewise chosen
from within the declared set. This keeps "what modes exist for this operation"
in exactly one place (the descriptor); everything downstream only subtracts.

### RUN-01 replaces string-sniffing, but not in this slice

RUN-01 (the twelve-value taxonomy above) is the typed replacement for
classifying a failure by sniffing substrings out of a free-text message — the
`l1_smoke._RECONSENT_TOKENS` / `_reconsent_error` matching of `"unauthorized"` /
`"forbidden"` is the in-repo example of the anti-pattern it supersedes.
**Reconnecting that classifier to RUN-01 is a separate later slice; W01 only
fixes the taxonomy it will target and does not touch `l1_smoke`.**

### The `vendors/` container anchor

`connections/vendors/__init__.py` is a committed anchor for an otherwise-empty
container this slice creates ONCE, for two reasons. First, **packaging**:
`setup.cfg` builds with `packages = find:` (`find_packages`), which discovers
only directories containing an `__init__.py` and drops every subpackage beneath
a directory that lacks one — even a `vendors/<slug>/` that has its own
`__init__.py`. So without this committed file, `vendors/` and all of it would be
absent from the wheel/sdist and a non-editable install would ship no provider
code (a build-artifact effect, not a source one — under an editable/source tree
PEP 420 namespace packages let `vendors.<slug>` import regardless). Second,
**race avoidance**: each provider stream (`W02`..`W14`) owns its own
`vendors/<slug>/` subpackage, and a single owner minting the anchor here stops
several streams landing in parallel from each trying to create `vendors/` and
colliding. **W01 creates the anchor and nothing under it** — no `vendors/<slug>/`
subdirectory is this slice's to make. The name is `vendors`, not `providers`,
deliberately: `src/kiro_crew/providers/` already exists and means LLM providers,
so a `connections/providers/` here would be one word for two different things in
one package tree.
