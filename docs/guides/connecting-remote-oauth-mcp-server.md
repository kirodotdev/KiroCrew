# Connecting a remote / OAuth MCP server

How to add and authenticate a **remote HTTP / OAuth** MCP server on the Kiro
Crew desktop app — the class of server you reach over `https://`, whose tools
you unlock by signing in through a browser, as opposed to a **local stdio**
server you launch with a `command`. The worked example is Miro's remote MCP
([`https://mcp.miro.com/`](https://mcp.miro.com/)), the flow that motivated this
guide. Miro is also a curated **Connections** provider, so the built-in card
or MCP-table **Sign in** action is the shortest path; the manual flow below
is for a custom Miro entry and applies to any OAuth-backed remote
server (Linear, Notion, Atlassian, a self-hosted OIDC-fronted service, …).

The short version is five moves, and every one of them has a trap that reads
like a dead end. **MCP Servers** covers moves 1 and 2
for you: it writes the server into a scope file the gateway reads, and the
rebuild copies it into the agent file with its `@ref`. The by-hand steps below
are for working in the files directly. An agent helping a user points them at
that page; it does not tell them to edit `kirocrew.json` or run `jq`/`sed` on it.

1. Add the server to the **agent's own** config, not just the Kiro global.
2. Mount it by adding its `@ref` to `tools`.
3. Start a session — nothing useful is *printed*.
4. Sign it in from the place its row on **MCP Servers** points to: the row's
   **Sign in**, a card under **Settings → Connections & MCP** for a provider listed
   there, or, when the row offers neither, a Kiro Agent chat: send a message
   that names the server and click **Authorize** on the banner Kiro Crew
   raises. The full table of what each row state means is in
   [Troubleshooting: a remote MCP server shows "Not checked"](../../src/kiro_crew/docs/troubleshooting.md#a-remote-mcp-server-shows-not-checked).
5. Complete the browser flow. After an in-chat sign-in, try the tools again in
   that same chat: on Kiro Agent the sign-in resets the server in that session.
   After a sign-in from the Connections card or the MCP Servers page, check in a new
   chat. If the tools are still missing, see
   [Tools register only in a fresh session](#tools-register-only-in-a-fresh-session).

If the browser step fails closed with a "credential or exfiltration pattern"
error, the provider's authorization host is not on Kiro Crew's recognized set
and you need the [`oauth_endpoints.json`](#if-the-host-is-not-recognized-the-oauth-endpoint-allowlist)
keystone. Each section below is one of those moves and its trap.

## Add it to the right config for your agent

Kiro Crew renders one agent file it fully owns —
`~/.kiro/agents/kirocrew.json` — and `kiro-cli` loads MCP servers with this
precedence (highest wins for a same-named server; different names are additive):

| Priority | Source | Owner |
|---|---|---|
| 1 (highest) | `mcpServers` in the agent JSON (`~/.kiro/agents/kirocrew.json`) | Kiro Crew gateway (`agent.rebuild_agent_config`) |
| 2 | workspace `.kiro/settings/mcp.json` | you |
| 3 (lowest) | global `~/.kiro/settings/mcp.json` | you |

A server in the workspace `.kiro/settings/mcp.json` starts only after you allow
it in that folder: the chat holds it back and shows an **Allow** card first
(see [../architecture/mcp.md](../architecture/mcp.md), "A folder's own MCP
servers wait for the person").

At render time the gateway **merges the Kiro global into the agent file**, so
the agent file is the superset kiro-cli actually loads — see
[../architecture/mcp.md](../architecture/mcp.md) ("Config file hierarchy" and
"Merge order"). That merge is why the naive "just add it to the global
`mcp.json`" instinct fails for the `kirocrew` agent: the agent pins
`includeMcpJson: false` (next section), so a server you hand-add to the global
*after* a render — or one the agent's `tools` never mounts — is
invisible to that agent.

The remedy is to put the entry where the agent will see it and grant it. A
remote server's shape is a `url` plus optional `headers` (see
[../reference/kiro-cli/mcp/configuration.md](../reference/kiro-cli/mcp/configuration.md),
"Remote server properties"):

```jsonc
// ~/.kiro/agents/kirocrew.json
{
  "includeMcpJson": false,
  "mcpServers": {
    "kirocrew-core":     { "command": "…", "args": ["mcp-core"] },
    "miro": { "url": "https://mcp.miro.com/" }
  },
  "tools":        ["@miro", "…"]
}
```

Two things make that entry usable, and both are required:

- The `"miro"` entry lives in the **agent's own** `mcpServers` (not only the
  global).
- The `@miro` ref is added to **`tools`**. A `@server` ref resolves against the
  agent's own `mcpServers` plus the global `mcp.json` — with no entry in either,
  the ref names nothing and mounts nothing
  ([../architecture/mcp.md](../architecture/mcp.md), "Managed servers").

> **Do not add the ref to `allowedTools` to make this work — it is not required,
> and it waives your governance ceiling.** `allowedTools` is kiro-cli's blanket
> auto-approve list: an auto-approved MCP tool is approved *locally* by
> kiro-cli, emits no permission request, and therefore never reaches
> `hooks.on_tool_call` — the PreToolUse plane carrying the always-on deny floor,
> the sensitive-path check and the governance ceiling. `tools` alone makes the
> server's tools **reachable**, which is all OAuth and normal use need; calls
> then go through the approval path like any other. Kiro Crew treats this list
> as governed state, not preference: every in-product writer of it must clear
> `platform.governance.may_skip_gate_now()` (which fails closed), and
> `kirocrew doctor` will **revoke** a `@ref` the ceiling disallows and log an
> `mcp_auto_approve_withheld` SEL event. A hand-edit is the one writer that
> clears no predicate, so grant it only as a deliberate, separate decision.

> The dashboard MCP / Integrations panel can add a remote server for you and
> write it into the scope files it manages. Hand-editing `kirocrew.json` is the
> equivalent when you would rather work in the file directly; either way the
> rebuild preserves servers you customized there.

## The `includeMcpJson` gotcha

This is the first round-trip and the one with the most misleading symptom. The
`kirocrew` agent ships with:

```json
{ "includeMcpJson": false }
```

The gateway already merges the Kiro global into the agent file, so with
`includeMcpJson: true` kiro-cli would merge that global a **second** time at
session start — producing duplicate entries and letting a stale path in the
global shadow the fresh path the gateway just resolved. Kiro Crew forces
`false` on every agent it manages to avoid that double-merge
([../architecture/mcp.md](../architecture/mcp.md), "`includeMcpJson` is pinned
false").

The consequence to internalize: **a server declared only in the global
`~/.kiro/settings/mcp.json` after a render is silently NOT loaded by the
`kirocrew` agent.** The symptom is that no session ever offers the server's
tools and no authentication banner is raised for it — the agent never connects,
so there is no `401` to trigger OAuth.

What makes that hard to read is the dashboard: the MCP panel's `kirocrew` badge
reads **green** for such a server anyway. That badge does not mean "loaded now"
— `mcp_discovery.list_servers()` computes it as *"will this load in Kiro Crew
sessions after the next rebuild"*, and since the rebuild inherits from the Kiro
global, membership in the global alone is enough to turn it green. So the panel
is reporting the future and the session is reporting the present, which is
exactly the gap `includeMcpJson: false` opens.

Together those read like a broken install: the dashboard says the server is
configured, and chat behaves as though it does not exist. It is neither broken
nor a typo — it is `includeMcpJson: false` doing exactly what it is pinned to
do. The fix is to add the server under **MCP Servers**, or, by hand, the previous section: put the server in the **agent
file** (`kirocrew.json`) and add the `@miro` ref to `tools`.
Once the agent can see the entry, the next session start detects that it needs a
sign-in.

## Authenticate it

With the server configured and granted, **start a session**. The KAS engine
connects to the server, is met with a `401`, and records that it needs a sign-in
([../architecture/design-notes/mcp-oauth-ownership.md](../architecture/design-notes/mcp-oauth-ownership.md),
"Path A"). It does not start OAuth while the session starts: send a message that
names the server, and the engine runs the OAuth flow itself. Kiro Crew's only view
of that flow is the engine's notifications. A server whose sign-in Kiro Crew holds
is the exception: it is signed in from its row, never in chat.

**The authorization URL is never printed into the transcript as text**, so a
session that comes up with no visible mention of the server is not a silent
failure. The engine hands the URL to Kiro Crew over `_kiro/openExternalUrl`,
which Kiro Crew maps to the same request as the ACP notification
`_kiro.dev/mcp/oauth_request`
([../reference/kiro-cli/acp.md](../reference/kiro-cli/acp.md), "MCP server
events"), and Kiro Crew renders it as an **inline banner** in chat — a lock
icon, `miro requires authentication.`, and an **Authorize** link that opens the
provider (`dashboard/chat_turn/mcp_session._emit_mcp_oauth_request`, rendered by
`McpOAuthBanner`). Requests the engine buffered while bringing MCP servers up
are flushed into the transcript at session init. On Kiro Agent, a server the
engine signs in to gets its banner when a message names it.

Two dashboard surfaces start the same sign-in outside chat:

- The **MCP Servers** page's per-server **Sign in** (`McpRowSignIn`) renders for a
  remote server when the Connections UI is unlocked, for a registry provider (Miro
  is present in `connections/registry.json`) and for a server you added from
  the dashboard (**Add**, then **Add your own**). It uses the same headless mint,
  authorization, and paste-back relay as the Connections card. The dashboard
  sends only the server's name, never a URL. Every other server's details get a
  sentence linking to chat instead: a local (stdio) server, a name containing `/`, a
  name that is a registry provider's slug, and any remote server added another
  way (by an agent, by a session, or by editing a config file).
- A Connections provider card drives its own consent flow; a banner for one of
  those is tagged so chat does not repeat a prompt the card already shows.

So there is no authorization URL to hunt for and copy out of a status panel.
For the manual flow, clicking **Authorize** in chat *is* step 4; for curated
Miro, use **Connect** or **Sign in** and follow the authorization link shown on
that surface. On success the chat banner, when used, flips in place to
`miro authenticated.`.

What "signed in" eventually looks like is visible on the dashboard's **MCP
Servers** page, which shows one of three statuses for a remote server
that answers with a `401` (or a `403` carrying `WWW-Authenticate`) and has no
static `Authorization` header ([../architecture/mcp.md](../architecture/mcp.md),
"Discovery and probing"):

| Status | Meaning |
|---|---|
| **Sign in needed** | A challenge was seen and no grant artifact exists yet — nobody has signed in. |
| **Signed in** | A grant artifact exists on disk. It reports that a sign-in happened, not that the token is still valid — the probe holds no token, so it cannot check validity. |
| **Not checked** | A bare `401`, or an older gateway: the probe observed nothing it could name. |

Reaching **Signed in** is what gives the flow an ending. Because the page is
served from the probe cache for its TTL, a row you just authenticated can still
read "Sign in needed" until it is checked again. The page does that itself when
the sign-in ends, and names the button to press if it does not.

With the Connections UI on (the default), a remote row can start the sign-in in
place, for a registry provider and for a server you added from the dashboard
alike:

- **Sign in** on a **Sign in needed** row opens the provider's approval link.
- **Sign in again** in the details of a **Signed in** server, or of an OAuth
  server that failed with `401`, first checks the held grant and asks for consent only when it no longer
  works (expired, revoked, or minted for other scopes).

When you add or edit a remote server from the dashboard, the gateway records its
name and URL in `config.json`, which agents cannot write. The sign-in is offered,
and minted, only while the server's configured URL still equals that record. A
server an agent or a session added, or one of yours whose URL was changed
outside the dashboard, keeps the chat guidance until you save it again from the
dashboard.

A server whose own `oauth` block names a `clientSecret` reaches only a Kiro
Agent engine that takes client secrets (one that announces
`mcpOAuthClientSecret`, with MCP sign-in saving on): Kiro Crew then hands the
secret to it directly and never writes it into the engine's config. An engine
that does not take them cannot sign in to it. The row cannot tell which engine a
chat gets, so it says that it can't be signed in to from here, and a new chat on an
engine that does not take secrets says the same in a notice that stays at the
top of the chat. Saving the secret on the server's row (below) keeps it out of
`mcp.json`. A server at the url of a vendor that has
not admitted Kiro yet (Canva, Dropbox and Square, which the Connections page
hides) says the same on Kiro Agent, with a line naming the vendor, unless its `oauth` block names a `clientId` of your own.

On Kiro Agent, an `oauth` block may also set `mode` (`"browser"`, `"enterprise"`,
`"auto"` or `"client-credentials"`) and `issuer`, and the engine uses them when
its version takes them: `enterprise` and `auto` from engine 0.66.109,
`client-credentials` and `issuer` from 0.66.149. An older engine gets the block
without them and signs in as before. A `client-credentials` server needs
`clientId` and `issuer`, and a client secret, which reaches an engine that takes
client secrets. Enter the secret in the server's details on the **MCP Servers**
page: those of any remote server whose `oauth` block names a `clientId` has a
**Client secret** line with a masked field. While no secret is saved, the line
reads "optional, for a confidential client": a public client (PKCE, no secret)
needs none. A `client-credentials` server always needs one, so its line reads
"not set". Kiro Crew keeps the secret in its
encrypted MCP sign-in vault, never in `mcp.json`, and never shows it again; the
row says only whether one is saved, and **Remove** deletes it. A new chat hands
it to the engine, and so does a new Bot session on Kiro Agent. The field is
there only while MCP sign-in saving is on (`agent.kas_persist_mcp_sign_in`);
otherwise the line says that no session would use a saved secret. A server that
an agent declares in its own spec has no row: put its secret in that agent's
`oauth.clientSecret`. A `clientSecret` in the server's own `oauth` block still works
and wins over a saved one; the row then says the secret comes from the server's
config. When the authorization server refuses the server's OAuth client while
Kiro Crew holds no secret for it, a chat says so, with a link to that row: if it
is a confidential client, add its secret there; otherwise check that the client
is allowed this sign-in flow. For a `client-credentials` server the chat says
plainly that it needs a client secret.

An `enterprise` or `auto` server gets its token from your organization's
sign-in. Set the organization up once at the top of **MCP Servers**: **Set up**
asks for the issuer URL and client ID your administrator registered (and an
optional name) and writes them as the `identityProvider` block of your Kiro
`mcp.json`. **Sign in to <host>** then opens your organization's sign-in page;
finish it in a browser on the computer the gateway runs on, since the sign-in's
callback listens there. The row turns **signed in**, and every new chat on Kiro
Agent uses that one sign-in. **Sign out** removes it. A chat whose server waits
for the sign-in says so, with a link to the row. Removing `mode` signs in to the
server directly instead.

## Complete the browser flow and select a team/tenant

Follow the **Authorize** link into a browser and complete the provider's consent
screen:

1. Sign in to the provider if you are not already.
2. **Select the right team / workspace / tenant.** Many providers scope a grant
   to one workspace, and the consent screen asks which one *before* you approve.
   Miro (and Slack, Notion, Atlassian, and most workspace products) work this
   way — approving under the wrong workspace yields a token that authenticates
   but sees none of the boards or projects you expected, which is easy to
   mistake for a broken connection. Watch for this selector and pick
   deliberately.
3. Approve the requested scopes.

The exact wording and layout of Miro's consent screen are not verified in this
repo (see the [UNVERIFIED note](#where-the-credentials-live-and-what-kiro-crew-can-see)
at the end), so treat the team/tenant selection as a step to *watch for* rather
than a pixel-exact walkthrough. On success the provider redirects to kiro-cli's
own local callback — which listens on the machine running the gateway — and the
token is written to disk.

That last detail bites when the browser is not on the gateway's machine. Driving
a **remote** gateway, the `localhost` callback is unreachable from your browser
and the tab ends on a connection error even though the code was minted. The
banner carries the recovery: expand *"Browser showed a connection error after
authorizing?"*, paste the full address the browser landed on, and **Complete
connection** relays it to the gateway, which replays it locally to finish the
exchange. It only delivers a code that was already minted.

## If the host is not recognized: the OAuth endpoint allowlist

If the browser step fails **before** you ever reach the provider, the failed
OAuth banner in the chat reads like this (host and path are the refused
authorization endpoint):

```text
Authentication failed: URL contained credential or exfiltration pattern
(endpoint: <host><path>). If you trust this identity provider, add
{"host": "<host>", "path": "<path>"} to "additional_authorization_endpoints"
in <Kiro Crew data home>/oauth_endpoints.json and retry
```

The failed banner renders the message's `error` field, so that is the on-screen
text. The last sentence appears only when writing the entry would clear the
rejection; a URL refused for a fixed credential, `http`, an explicit port or a
host the file cannot hold (an IP literal, or a name without a letter TLD) shows
the bare reason. The transcript row's own `content` is a longer prose version
of the same notice. A sign-in URL on this machine (`localhost`, `127.0.0.1`,
`::1`) is the one case with a different hint: the file cannot hold a loopback
host, so the banner says that a local MCP server that needs no sign-in usually
lands here when its first connection failed and the MCP client fell back to
OAuth, and suggests checking that the server is running and starting a new chat.
The authorization URL was rejected by Kiro Crew's gate, not by the provider.
Kiro Crew scans consent URLs for credential-exfiltration patterns, and it
relaxes the base64-blob / query-length heuristics **only** for authorization
endpoints it recognizes by exact `(host, path)`. That recognized set is
code-owned — read its current contents from
`security._OAUTH_AUTHORIZATION_ENDPOINTS`; it covers the Connections launch
providers' MCP authorization servers plus the classic web-OAuth hosts.
**Miro is in it** (`mcp.miro.com` + `/authorize`), so the public Miro MCP
server needs no entry of your own; a host outside that set whose consent URL
exceeds the query-length heuristic fails closed instead. The fix is
agent-fenced with no dashboard writer, so three surfaces name it: the chat banner
that reports the rejection (`dashboard/chat_turn/mcp_session.py`) names the remedy inline,
and the Connections card and the MCP table's **Sign in** control (`McpRowSignIn`)
each name the refused endpoint, show the remedy line and link to this section.

The remedy is the operator keystone **`oauth_endpoints.json`**, which extends
the recognized set without weakening the gate. Create or edit it in the Kiro
Crew data home — `config_dir()/oauth_endpoints.json`, which respects
`KIROCREW_HOME` (typically `~/.kiro/crew/oauth_endpoints.json`):

```json
{
  "additional_authorization_endpoints": [
    { "host": "<auth-host>", "path": "/<exact-authorize-path>" }
  ]
}
```

### Validation rules

Every entry is validated strictly (`security._validate_operator_oauth_entries`);
an invalid entry is skipped with a warning rather than failing the whole file.

| Field | Rule |
|---|---|
| `host` | Lowercase LDH (letter/digit/hyphen) dot-labels ending in a letter TLD. **No** IP literal, wildcard, port, scheme, userinfo, or percent-escapes. Matched against the lowercased host. |
| `path` | **Exact and case-sensitive.** Must start with `/`, be `<= 512` chars, and must not contain `;` `?` `#` `%` `\` `..` or any whitespace. |
| whole file | At most **50** entries (extras beyond the cap are ignored). |

Two constraints are enforced by the **gate**, not the file, and cannot be
relaxed through it: the endpoint must be **HTTPS** and must carry **no explicit
port**. Listing a host here only exempts it from the base64-blob / query-length
heuristics on known OAuth params; fixed-credential patterns, heavy
percent-encoding, userinfo, fragments, and backslashes stay rejected
unconditionally.

### Behavior and posture

- **Fail-soft.** A missing, unreadable, corrupt, or non-object file yields the
  **empty** extension set. A mangled file never widens trust.
- **Agent-fenced keystone.** The file is an OS read-only keystone leaf: the
  agent cannot write it in any sandbox mode, so a prompt-injected agent cannot
  author its own trust widening. Kiro Crew's tool gate also refuses the agent's
  reads of it; that read refusal rests on the tool gate, not on the OS layer. The operator **hand-edits it
  out-of-band** — there is deliberately no dashboard writer.
- **No restart needed.** The loader is keyed on the file's stat (path, mtime,
  size), so a hand-edit takes effect on the **next check** with no gateway
  restart.

You must supply the provider's **actual** authorization host and path. Obtain
them from the provider's authorization-server metadata (RFC 8414 —
`/.well-known/oauth-authorization-server`), reached from the server's own
RFC 9728 protected-resource document — the same route the code-owned pairs were
derived from. Neither the rejected banner nor the log echoes the URL that was
refused (its query carries state and PKCE material, and logging a URL that
tripped the credential scanner would defeat the scanner). The banner shows only
the sanitized host and path of the refused endpoint. Check that pair against the
provider's metadata before you add it, because an override widens trust.
**Miro's exact authorization endpoint is verified in this repo** as
[`https://mcp.miro.com/authorize`](https://mcp.miro.com/authorize) and is
already in the code-owned set, so do not add an operator override for it. For
another provider, obtain the actual host and path from its advertised metadata
and enter them exactly; the `path` comparison is byte-exact.

## Static header vs OAuth (and scopes)

OAuth is not the only way to authorize a remote entry. You can instead put a
static bearer token directly on the server config:

```json
{ "url": "https://mcp.example.com/", "headers": { "Authorization": "Bearer ${TOKEN}" } }
```

This **bypasses OAuth entirely**: the probe resolves any `${VAR}`/`${env:VAR}`
reference in the header value (the same credential-filtered expansion the
gateway applies to declared env — an unresolved reference stays literal) and
sends the result on the handshake (`mcp_discovery_remote.py`), so no browser flow
happens. The failure modes differ accordingly — a `401` on an entry whose sent
`Authorization` header carried a real, resolved credential stays a hard `error`
(a supplied credential was rejected), whereas a `401` on an entry with **no**
static header — or one whose reference did not resolve, because a missing or
credential-filtered variable supplies nothing — is the `needs_auth` /
"Sign in needed" path described above.

A `secret://` vault reference is not resolved in a remote server's headers. The
probe reports such a header as an error and does not contact the server; see
[Remote (URL) servers: headers are not resolved](secrets-env.md#remote-url-servers-headers-are-not-resolved).

For an OAuth server, an optional internal `scopes` list maps to the wire
`oauthScopes` field (`mcp_utils._wire_scopes`). It is all-or-nothing: the field
is **dropped whole** when it is absent, empty, or malformed. When it is dropped,
the entry authorizes with the **provider's default grant, which can be WIDER
than the list you wrote on disk**. A malformed value logs a warning so the swap
is diagnosable from the log rather than only from the consent screen.

On client type: kiro-cli registers as a **public client** via Dynamic Client
Registration (DCR) — `client_secret: null`, PKCE-protected — recorded in the
paired `.registration.json` alongside its `client_id`, callback `redirect_uri`,
and `scopes` (see
[../reference/kiro-cli/mcp/oauth-token-storage.md](../reference/kiro-cli/mcp/oauth-token-storage.md),
"`.registration.json`").

**Three OAuth fields are configurable on a remote entry, and the dashboard API
exposes only the public one.** To skip DCR against a provider that pre-registers
clients, set `clientId` on the entry: Kiro Crew maps it to the wire field
`oauth.clientId` (`mcp_utils.kiro_oauth_wire_entry`, and `kiro_entry_client_id`
reads it in either spelling). kiro-cli's `oauth` block also accepts
`clientSecret` — when it is present alongside `clientId`, DCR is skipped and
the secret is presented at the token endpoint (a **confidential** client) — and
`redirectUri`, which pins the loopback listener's host (`127.0.0.1` or
`localhost`), port and path so it matches a redirect URI registered in a vendor
console. Neither of those two is settable through `POST /api/mcp/custom`.
Avoid hand-writing a `clientSecret` into an entry: it sits in plaintext in a
file the agent can read. For a server you added yourself, enter the secret on
its MCP Servers row instead (above), which keeps it in the encrypted MCP sign-in
vault for chats on Kiro Agent; a `clientSecret` in the entry still wins over it.
For a provider in the registry, the supported path is a
**Connections registry provider** with `auth.mode: "preregistered"` — the
operator enters the client under **Settings → Connections & MCP**, the secret goes to
the encrypted vault, and Kiro Crew writes all three fields into the emitted
spec itself (see
[../system-specs/modules/connections.md](../system-specs/modules/connections.md),
"Pre-registered OAuth clients", and the runbooks under
[oauth-app-registration/](oauth-app-registration/README.md)).

## Tools register only in a fresh session

On KAS, a sign-in started from a chat resets that server in the same session
(`_kiro/mcp/resetServer` with OAuth), so its tools usually appear without a new
chat. If they stay missing after authenticating:

1. **Drain the warm pool, or restart the gateway.** Do this *first*.
2. **Then** start a fresh chat / session.

With MCP sign-in saving off (`agent.kas_persist_mcp_sign_in`), a grant the
engine holds only in memory does not survive a drain or restart: use the chat
you authorized from instead, or sign in again in the fresh one.

**A new chat on its own is not enough, and this is the step that looks like the
sign-in failed.** "New session" does not imply "new process": a new session
claims a pre-spawned provider from the warm pool whenever one is available
(`session_pool._claim_from_pool` / `_drain_and_claim`), and the only things that
disqualify a pooled process are a mismatched agent name and the pool TTL —
never its MCP authentication state. So a chat opened straight after
authenticating can be served by a subprocess that started *before* the token
landed and cached its tool list without the server. Draining first is what makes
the fresh session actually cold.

Until then the tools will look absent even though the sign-in succeeded.

## Where the credentials live (and what Kiro Crew can see)

`kiro-cli` owns the OAuth chain end to end. On a successful sign-in it writes a
**paired** set of files, keyed by `sha256(origin + path)` of the server URL, in
`~/.aws/sso/cache/`:

```text
<sha256(origin+path)>.token.json          ← the OAuth bearer + refresh token
<sha256(origin+path)>.registration.json   ← the DCR client metadata
```

Both **survive a restart**. Full layout, contents, and the "sign out" file
recipes are in
[../reference/kiro-cli/mcp/oauth-token-storage.md](../reference/kiro-cli/mcp/oauth-token-storage.md).
A consequence worth knowing: removing only the MCP config entry leaves a usable
refresh token on disk, so a later reconnect silently resumes the old grant
(`mcp_grant.py`).

Kiro Crew **stats these files for presence** (`mcp_grant.grant_presence`) to
render the "Signed in" badge, but **nothing in that module opens a token file**
(`mcp_grant.py`): it reads no token value. So Kiro Crew can report neither the
**effective granted scope** nor the **expiry** of a Miro token. Miro is a
curated provider in `connections/registry.json`, so it participates in the
Connections mint, reconnect, and ownership lifecycle; that still does not make
the token bytes or their live validity visible to Kiro Crew.

> **UNVERIFIED.** Miro's effective granted scopes, token expiry, and exact
> consent-screen layout are not measured by this repo. The authorization server,
> DCR/PKCE support, registry entry, and authorization endpoint are verified; use
> the provider's consent page and revocation UI as the source of truth for a
> particular grant.

## Related

- [../architecture/mcp.md](../architecture/mcp.md) — config hierarchy,
  `includeMcpJson` pinning, `@server` ref resolution, and the discovery /
  probing badges.
- [../architecture/design-notes/mcp-oauth-ownership.md](../architecture/design-notes/mcp-oauth-ownership.md)
  — why kiro-cli owns token custody and what Kiro Crew can and cannot see.
- [../reference/kiro-cli/mcp/oauth-token-storage.md](../reference/kiro-cli/mcp/oauth-token-storage.md)
  — where the paired token files live, their contents, and the file-level
  "sign out" recipes.
- [../reference/kiro-cli/mcp/configuration.md](../reference/kiro-cli/mcp/configuration.md)
  — the `mcpServers` schema, remote-server `url` / `headers`, and loading
  priority.
- [enterprise-mcp-governance.md](enterprise-mcp-governance.md) — when an
  enterprise MCP registry, rather than OAuth, is why a server will not connect.
- [../../src/kiro_crew/docs/troubleshooting.md](../../src/kiro_crew/docs/troubleshooting.md)
  — the user-facing "MCP tools not working" checklist.
