# Connections

**Connections** is the one page for everything outside Kiro Crew that an agent can
reach: the MCP servers this install runs, and the third-party services you have
signed into. A curated vendor connects in a click and its tools appear in your next
session; a server nobody curated is added by hand on the **MCP Servers** page
(beside this one in Settings, or **Customize → MCP Servers**, `/mcp`) and behaves the same way afterwards. The page
also reports whether each one is actually answering, which is usually the question
you came with.

Open it from the sidebar: **Settings → Connections & MCP**. The older
`/connections` address still works and redirects there.

The gallery ships on. To remove every Connections surface from an install, set
`connections_ui: false` in that instance's `config.json`. Config is read live, so
neither direction needs a gateway restart, and with the gallery off chat is again
the only place a sign-in is offered.

## The page

The page has two groups: **Your connections**, and **Available** for everything you
can add. The search box filters both.

- **Add.** Press **Connect**, sign in on the page that opens, and come back. If the
  last page did not load, press **Last page didn't load?** and paste its address.
- **See and change.** **Manage** opens a connection's details beside the cards: its
  address, when it was last checked, where it is on, and what the agent may do with
  each tool (**Always allow**, **Ask** or **Off**). Under **On in**, the **Kiro Crew**
  switch is for every chat here, whichever agent harness runs it (Claude Code and Codex
  included), and **Kiro CLI and IDE** is for those programs outside Kiro Crew. The page
  does not list or change Claude Code's or Codex's own config files. A tool change
  reaches a chat that is already open after **Restart open chats**. What Kiro CLI's own
  file, `~/.kiro/settings/mcp.json`, switches off is turned on in that file: the details
  name it.
- **Remove.** **Disconnect** is in the **⋯** menu and in the details, whatever state
  the connection is in. It deletes the sign-in here and links to the page where you
  can end it at the provider too.

| Status | Meaning | What to do |
|---|---|---|
| **Connected** | It answers and lists its tools | nothing |
| **Signed in** | You are signed in; a chat is the real check | nothing |
| **Sign in needed** | Chats can use it after you sign in | press **Sign in**, or **Change token** if you connected with an access token |
| **Can't connect** | It did not answer the last check | press **Reconnect**; the details show the error |
| **Not checked** | It can't be checked from here; chats can still use it | nothing |
| **Blocked by policy** | Your organization does not allow it | ask your admin |
| **Off** | Chats do not get it | turn it on in the details |

**Sign-ins**, at the bottom, holds one switch, **Remember sign-ins across sessions**:
off, Kiro Agent keeps its MCP sign-ins only until its program stops, so a new chat can ask you
to sign in again. On, new Kiro Agent chats reuse your saved MCP sign-ins, also in chats of people you share Kiro Crew with. Turning it off keeps
your saved sign-ins.

## The vendor catalogue

`src/kiro_crew/connections/registry.json` holds the curated providers. A catalogue
entry is what lets Kiro Crew offer a one-click **Connect** instead of asking you for
a URL: the entry carries the vendor's MCP endpoint, the scopes worth asking for, the
revoke page to send you to later, and a baseline of the vendor's published OAuth
metadata that a nightly job watches for drift.

Of those, the entries in the first two rows below render a card today:

| Entry state | Card | Why |
|---|---|---|
| Launch gate passed | **Connect** | A human has walked the whole flow on this provider and recorded its revoke surface. Seven entries: Notion, Linear, Atlassian, Stripe, Vercel, GitLab, TickTick |
| Needs an operator-registered OAuth app | **Connect**, with "Needs a one-time setup." behind the card's warning icon | The vendor refuses runtime client registration, so **Connect** first opens the steps: create the app there, paste its keys here, sign in. Google is one card: pick the products, copy the redirect addresses of all six at once and paste one set of keys. Slack needs both its Client ID and its Client Secret, and connects only when Kiro Crew does the sign-in itself (the Crew-owned sign-in preview on, chats on Kiro Agent); the first two steps open these settings. Nine entries: GitHub, Asana, Gmail, Google Drive, Google Calendar, Google Sheets, Google Docs, Google Slides and Slack |
| Launch gate not yet walked | hidden | The entry exists so the nightly metadata check covers it; nothing about it is claimed to you yet |
| Vendor admits clients by allowlist or waitlist | hidden | No per-install app can satisfy it, which is a dead end rather than an instruction. Three entries: Canva, Dropbox, Square |

Every entry also carries a `category` — eight buckets, from `developer-tools` to
`payments-finance` — and a `tier`. Both are catalogue metadata. **Tier is not
latency and not quality**: tier 3 means the vendor gates clients by allowlist, which
is the same fact as the hidden row above.

A hidden entry is not a missing feature. If a vendor you want is in the catalogue but
has no card, you can still add its MCP endpoint by hand as an ordinary remote server
— you give up the curated scopes, the revoke link and the **Sign in** control, and
you keep the tools. A vendor that admits clients by allowlist or waitlist (the last
row above) is the exception on the Kiro Agent harness: until it admits Kiro, a row at
its url reads **Sign in needed** and says the sign-in cannot finish, unless its `oauth` block names a `clientId`
of your own. A confidential client's secret goes on that server's row on the
**MCP Servers** page.

### Connecting from a chat

You do not have to open this page first. Ask for something in a service that is
not connected, such as "what is in my Gmail inbox?", and the agent puts a
**Connect** card in the chat. Press **Connect**, sign in on the provider's own page,
and the agent carries on with what you asked.

For a provider in the second row above, the card shows the OAuth app form the first
time: enter the Client ID and Client secret there and press **Save**, then
**Connect** on the same card. One Google app serves all six Google products, and a
Save on any Google card sets up the others. The agent never sees what you type
into the form.

When a sign-in Kiro Crew holds for a provider shown in the Connections catalogue stops working and a tool call is refused for it (the call needs a new
sign-in, or the provider answers 401 to a fresh token), Kiro Crew puts the connect
card in the chat itself: it offers **Reconnect** while the broken sign-in is
still stored, and **Connect** when none is left. It does so only in a turn you
sent in the dashboard, not in a sub-agent, a scheduled job, an app's session or
a channel turn, and only once per chat and provider while that card waits.
A refresh that fails because the provider did not answer raises no card: the
call fails with an error asking you to try again. A sign-in that fails while
the chat is still loading the provider's tools, before any tool call, raises no
card either: sign it in again under **Settings → Connections & MCP**.
A server you added by hand gets no such card: sign it in again on the **MCP
Servers** page.

## Adding your own MCP server

Anything not in the catalogue is added by hand on the **MCP Servers** page
(**Settings → Connections & MCP**, or **Customize → MCP Servers**, `/mcp`), not on
the Connections page. A server takes
one of two shapes, and exactly one:

**stdio** — Kiro Crew launches a local process and talks to it over its pipes:

```json
{ "command": "npx", "args": ["-y", "some-mcp-server"], "env": { "API_REGION": "us-east-1" } }
```

**remote** — an HTTP endpoint Kiro Crew calls over the network:

```json
{ "url": "https://mcp.example.com/" }
```

`command` and `url` are mutually exclusive; the URL must be `http://` or `https://`.
`args` and `env` belong only to the stdio shape. When you paste a block of several
servers, every entry is validated before any of them is written, so a single bad
entry fails the whole paste rather than half-applying it. A name already configured
anywhere is refused rather than overwritten.

Adding, removing or switching a server can restart your open chats, as sharing one
does. A busy chat restarts when its reply ends. The page says so above the list. Calls
running on other servers go on. A server you turn off or remove takes no new calls, and
a call running on it has a minute to end. Some changes still restart every shared server,
for example sharing the first one or turning off the last: then every running call to a
shared server has 10 seconds to end, and every open chat restarts.

**MCP Servers** is the place to add or turn on a server. The default agent's spec,
`~/.kiro/agents/kirocrew.json`, is rebuilt on every gateway start from this list,
`~/.kiro/settings/mcp.json` and installed apps, so it is not edited to add one. A
stdio server whose program is not found on this computer is dropped from that spec;
if a server's tools are missing in chat, check its row on MCP Servers first.

### Remote servers that need a sign-in

A remote server usually answers the first request with a `401`, and that is the whole
trigger — there is no command to run. The harness (`kiro-cli`, or the KAS engine)
runs the OAuth exchange itself, so **start a session** and watch chat: a banner appears with a lock icon, the
server's name, and an **Authorize** link. The authorization URL is never printed into
the transcript as text, so a session that mentions nothing is not a silent failure —
the banner is where it lives.

Follow the link, and on the consent screen **pick the right workspace or tenant
before approving**. Most workspace products scope a grant to one of them, and a grant
approved under the wrong one authenticates cleanly while seeing none of your data,
which reads exactly like a broken connection.

Curated catalogue rows get a second route: a per-row **Sign in** control, and the
provider's own card. Minting is deliberately fenced to catalogue providers, so a
hand-added row — even one pointing at a vendor that *is* in the catalogue — is sent
to chat instead. That is accurate routing, not a missing button. On the Kiro Agent
harness, a row at the url of a vendor that admits clients by allowlist or waitlist
reads **Sign in needed** and says the sign-in cannot finish, unless its `oauth` block names a `clientId`
of your own (see [The vendor catalogue](#the-vendor-catalogue)).

Two other ways to authorize a remote server:

- **A static token instead of OAuth.** Put `"headers": {"Authorization": "Bearer ${TOKEN}"}`
  on the entry and no browser flow happens at all. A `${VAR}` reference is resolved
  when the handshake is sent; an unresolved one stays literal, which then reads as a
  server asking for a sign-in.
- **An operator-registered OAuth app**, for the vendors that refuse runtime
  registration. See [credentials](#credentials-and-what-kiro-crew-can-see) below.

### The tools appear in the next *cold* session

A running `kiro-cli` process caches its token and its tool list in memory, so a file
on disk changing does not reach a session that is already alive. Kiro Crew also keeps
a warm pool of pre-spawned processes, and a new chat claims one of those whenever it
can — which means **a new chat alone is often not enough**, and this is the step that
looks like the sign-in failed.

After authorizing: drain the warm pool (or restart the gateway) **first**, then start
a fresh session.

### Render: an API key instead of a sign-in

Render hosts an MCP server at `https://mcp.render.com/mcp`. It is not in the
catalogue: Render's sign-in refuses apps it has not registered itself and documents
no way to register one, so a sign-in started from Kiro Crew cannot complete. It
takes a Render API key instead.

Before you connect it:

- **Some tools change your account.** They create services and databases that
  Render bills for, overwrite all of a service's environment variables (any left
  out are deleted), and start deploys. Rollback is not one of the server's tools;
  roll back in the Render Dashboard.
- **The agent holds the key.** A `.env` value reaches the agent's shell, so the
  agent can also use the key through Render's own API, which can delete services and
  databases. Picking a workspace in step 4 does not limit the key. Use one you are
  willing to hand to the agent.
- **Removing the server does not revoke the key.** Revoke it on Render's Account
  Settings page.

To connect it:

1. Create an API key on your Render **Account Settings** page.
2. Add `RENDER_API_KEY=<your key>` to `~/.kiro/crew/.env`, then stop and start the
   gateway ([Credentials](configuration.md#credentials)).
3. Add a [remote server](#adding-your-own-mcp-server) named `render`:

   ```json
   { "url": "https://mcp.render.com/mcp", "headers": { "Authorization": "Bearer ${RENDER_API_KEY}" } }
   ```

4. In a [cold session](#the-tools-appear-in-the-next-cold-session), tell the agent
   which Render workspace to use. Every Render tool acts on the workspace it selects.

### Bland.ai: an API key instead of a sign-in

Bland.ai is not in the catalogue. Its hosted MCP server, `https://api.bland.ai/v1/mcp`,
has no runtime client registration for OAuth, so the chat **Authorize** link cannot
finish. Connect it with an API key instead.

**Know what the key can do first.** Restricted keys cannot connect, so the key has
full access to one Bland organization. Through it the agent can place real phone
calls and send texts billed to that organization, spend and buy credits, buy phone
numbers and plans, deploy agent versions to production, and create more API keys;
`call_bland_api` reaches any write endpoint of the Bland API. Bland's
[tool reference](https://docs.bland.ai/integrations/mcp/tools) marks each tool that
does. Bland's server never asks before running one. Kiro Crew does not ask either in
a scheduled job set to `approval_mode: "auto"`, or wherever `agent.approval_mode`
applies while it is at its default, `"auto"`, messaging-channel sessions included.

1. Set `agent.approval_mode` to `"interactive"`. Every chat and channel follows it
   from its next turn.
2. Create a full-access API key in the Bland dashboard, and add
   `BLAND_API_KEY=<your key>` to `~/.kiro/crew/.env`.
3. Add the server on **MCP Servers**, and enable it:

   ```json
   { "mcpServers": { "bland": {
       "url": "https://api.bland.ai/v1/mcp",
       "headers": { "Authorization": "Bearer ${env:BLAND_API_KEY}" } } } }
   ```

4. Start a fresh session, as described above.

An unrecognised `.env` line reaches every process the gateway starts, the agent's
own shell included, so the agent can read this key. When you stop using it, delete
it in Bland, along with any key you did not create yourself: removing the server
from MCP Servers revokes nothing.

### Redmine: a local server and an API key

Redmine has no hosted MCP server, and every Redmine is its own site, so it has no
catalogue card. A community server,
[`redmine-mcp-server`](https://github.com/jztan/redmine-mcp-server) (MIT), runs on
your machine and calls your Redmine's REST API with your API key. Kiro Crew does not
maintain or review it. These steps were checked against its version 2.20.0 and
Redmine 7.0.

Before you connect it:

- **The agent holds the key, and the key acts as you.** It carries every permission
  your Redmine account has, and a `.env` value reaches the agent's shell, so the
  agent can call Redmine's API with it directly, deleting included. The tool list in
  step 4 does not limit the key.
- **Removing the server does not revoke the key.** Reset it on your Redmine
  **My account** page.

To connect it:

1. Have a Redmine administrator tick **Enable REST web service** (Administration →
   Settings → API). Then copy your **API access key** from **My account**.
2. Add `REDMINE_API_KEY=<your key>` to `~/.kiro/crew/.env`, and install
   [uv](https://docs.astral.sh/uv/), which provides `uvx`.
3. Run `kirocrew config set hooks.confirm_tools '["@redmine/manage_time_entry"]'`,
   keeping any patterns you already list there. A server added on MCP Servers is
   otherwise approved for every tool, so not even a time entry would ask first.
4. Choose **Add → Add your own**, paste this block, and add it. Do not add it from
   **Find a server**: the registry's entry leaves out `REDMINE_MCP_TRANSPORT`, and
   without it the server opens a network port on every interface instead of talking
   to Kiro Crew. Set `REDMINE_URL` to your Redmine, and `ATTACHMENTS_DIR` to an
   absolute path of an empty folder; otherwise the server makes an `attachments`
   folder in the session's project.

   ```json
   { "mcpServers": { "redmine": {
       "command": "uvx",
       "args": ["redmine-mcp-server@2.20.0"],
       "env": {
         "REDMINE_URL": "https://redmine.example.com",
         "REDMINE_API_KEY": "${env:REDMINE_API_KEY}",
         "REDMINE_MCP_TRANSPORT": "stdio",
         "ATTACHMENTS_DIR": "/home/you/redmine-mcp",
         "REDMINE_MCP_ALLOW_TOOLS": "list_redmine_projects,list_redmine_issues,get_redmine_issue,create_redmine_issue,update_redmine_issue,list_time_entry_activities,manage_time_entry" } } } }
   ```

5. Stop and start the gateway, then start a
   [cold session](#the-tools-appear-in-the-next-cold-session).

Then ask in chat: list the issues assigned to you, explain one, update one, or
create one in a project you name.

**Logging time, with your approval.** Kiro Crew has no timer, so nothing measures
the agent's own working time. Instead, in one chat, tell the agent when you start on
an issue and when you stop, and ask it to note the time at each. It then proposes a
time entry with the hours in between, an activity and a comment, and writes it with
`manage_time_entry` only after you approve that call, while the chat's approval mode
is **Normal** or **Reads**. **Trust** and **YOLO** approve it without asking. A
messaging-channel session asks only while `agent.approval_mode` is `"interactive"`.

## Credentials, and what Kiro Crew can see

Who runs the OAuth chain depends on the backend and one preview:

- **kiro-cli** runs it end to end on the Kiro CLI backend, and on KAS for any
  server Kiro Crew does not sign in itself.
- **The KAS engine** runs it on the KAS backend, and hands the result to Kiro
  Crew to keep (below).
- **The gateway itself** runs it for a Connections card while the **MCP sign-in
  by Kiro Crew** preview (`dashboard.feature_previews.crew_oauth`, off by default)
  is on and chats run on a harness that reaches it through the gateway bridge (KAS,
  Claude Code and the other bridged harnesses): it opens the consent page, swaps the
  code for tokens, keeps the pair in your Settings → Secrets vault, refreshes it
  before it expires, and serves the access token to those chats. **Disconnect**
  revokes it upstream and deletes the vault entry.

On a harness other than Kiro CLI and KAS, a sign-in from the Connections page or
the MCP Servers table that Kiro Crew does not hold runs on kiro-cli, and those
chats do not read its grant.
Claude Code's own MCP sign-in cannot open a browser in a session Kiro Crew starts,
so with the preview off a Claude Code chat gets an OAuth server's tools only from a
sign-in you made in Claude Code itself. The MCP Servers row says so beside its
sign-in control, naming the harness. Where the harness reaches the preview, the row
also links to it, unless the bridge cannot serve that server (a legacy SSE server you
added, or one that sends its own credential header, for example). A DCR card such as
Atlassian carries the "Some chats can't use this kind of sign-in yet" caveat.

On the Kiro CLI backend, a successful sign-in writes two
files into kiro-cli's own cache directory, keyed by a hash of the server's URL — one holding
the bearer and refresh token, one holding the client registration. Both survive a
restart.

On the KAS backend (`agent.acp_backend = kas`) `kiro-cli`'s cache is not written.
With `agent.kas_persist_mcp_sign_in` on (the default), the engine hands its tokens and
client registration to Kiro Crew, which keeps them in a dedicated encrypted vault
under `<data home>/kas/mcp-grants/`, apart from your Settings → Secrets vault. With it
off, the engine holds the sign-in in memory and loses it when it exits.
With this setting off, the badge ignores any entries left in the vault.

**For kiro-cli and KAS grants, Kiro Crew checks whether those files exist and never
opens them.** For the KAS
vault it checks whether the server's entry name is listed; it opens no key file and
decrypts nothing. That is what the "Signed in" badge reports: a sign-in happened, not
that the token is still valid. It also means Kiro Crew can tell you neither the
granted scope nor the expiry, and there is no place in the product where the token of
such a sign-in can be printed.

**An access token instead of a sign-in.** GitHub's server also accepts a personal access
token, which needs no OAuth app. Kiro Crew asks GitHub whether it accepts the token
before it saves anything, then keeps it in your Settings → Secrets vault as
`CONNECTIONS_GITHUB_ACCESS_TOKEN` and writes only a reference to it into `mcp.json`. The
page never shows it again. Like the client secret below, it is also written into the
generated agent file that new chats read (`~/.kiro/agents/`, readable by your user only),
so give the token only the access you need. What the agent can do on GitHub is what the
token allows. **Disconnect** removes the token from this machine; it stays valid until you
delete it on GitHub.

If you decline a sign-in on the provider's page, the first Connect is undone: the server
it had added is removed and the card is as it was. A declined **Reconnect** keeps the
connection you had.

One consequence worth knowing: **removing a server's config entry does not revoke its
grant.** The token files are keyed on the URL, not on the entry, so a later reconnect
silently resumes the old grant. Use the card's **Disconnect**, or the vendor's own
revoke page, when you mean to end access.

For the vendors needing an operator-registered app (GitHub, Asana, the six Google
cards and Slack), the split is:

| Half | Where it goes |
|---|---|
| Client ID | `config.json`, under `connections.oauth_clients.<slug>.client_id` |
| Client secret | the encrypted vault, as `CONNECTIONS_<SLUG>_CLIENT_SECRET` |

Enter both under **Settings → Connections & MCP → Connections**: **Connect** on the
vendor's card opens the steps, with each value the vendor's form asks for, the exact
redirect URI included, and a copy button beside it. **Change keys** in the card's **⋯** menu
replaces or removes them later. The form is write-only for the secret: it never reads
one back, so a screenshot of it leaks nothing. An environment pair
(`KIROCREW_CONNECTIONS_<SLUG>_CLIENT_ID` and `_CLIENT_SECRET`) overrides both, for
containers and CI. Only the gateway reads that environment secret: agent processes
and scheduled jobs start without it. The registered redirect URI is fixed and cannot be renumbered —
every operator who followed the runbook registered that exact string.

The GitHub card asks for `repo`, `read:org` and `read:user`. GitHub's MCP server
answers HTTP 403 to most repository tools, `list_issues` included, without `repo`,
and `repo` also grants read and write on private repositories. A GitHub connection
made before the card asked for `repo` keeps its old grant: press **Disconnect**,
then **Connect**, so GitHub asks for the new access. **Reconnect** alone can ask
for the old access again, because it keeps the scopes stored with the entry.

A card asks for its own list of scopes. To ask for others, edit the `scopes` list of
its entry in `mcp.json`, then press **Reconnect**: Kiro Crew asks for exactly that list.
Disconnect removes the entry, so a later Connect asks for the card's own scopes again.

Do not hand-write a client secret into a server entry instead. A secret there sits in
plaintext in a file the agent can read. For a remote server you added yourself whose
`oauth` block names a `clientId`, enter the secret on its row on the **MCP Servers**
page (the **Client secret** line): Kiro Crew keeps it in its encrypted MCP sign-in
vault, never in `mcp.json`, and hands it to new Kiro Agent chats and Bot sessions.
The line works only while MCP sign-in saving is on (`agent.kas_persist_mcp_sign_in`);
a `clientSecret` still written in the entry wins over a saved one. See [Secrets vault](secrets-vault.md) for what
the vault refuses the agent, and [Blocked commands](blocked-commands.md) for what
happens when the agent tries to read one anyway.

## Atlassian organization admin checklist

An Atlassian organization admin can limit which apps may sign in to Atlassian's
MCP server and what they may do there. With those limits on, an Atlassian
sign-in from Kiro Crew, or its tool calls, fail until the admin allows this
install. This section is the list to hand that admin. It mixes two sources, and
each part says which: what Kiro Crew does (from its source), and what Atlassian
Administration offers (from Atlassian's docs, not walked by Kiro Crew on a real
organization).

**1. The redirect address (Kiro Crew).** The Atlassian card shows the address
this install signs in with, behind the warning icon beside **Connect**. Copy
it from there. Which address applies depends on what runs the sign-in:

| What runs the sign-in | When | Redirect address | Domain entry the admin needs |
|---|---|---|---|
| Kiro Crew itself, local | The **MCP sign-in by Kiro Crew** feature preview (`dashboard.feature_previews.crew_oauth`, which also covers the Atlassian card) is on, chats run on a backend Kiro Crew bridges such as Kiro Agent, and `dashboard.url` is not a public HTTPS address | `http://127.0.0.1:48100/callback` | `http://127.0.0.1:*/**` covers it |
| Kiro Crew itself, on a gateway with a public HTTPS `dashboard.url` | As above, with `dashboard.url` set to `https://<dashboard host>` | `https://<dashboard host>/api/connections/oauth/callback` | `https://<dashboard host>/**`, its own entry |
| Kiro CLI or the KAS engine | Every other case | A loopback address whose port that runtime picks at each sign-in | `http://127.0.0.1:*/**` and `http://localhost:*/**` |

**2. What to allow in Atlassian Administration (Atlassian's docs).** Everything
below lives at [admin.atlassian.com](https://admin.atlassian.com): pick the
organization, then **Connectors → Atlassian MCP server**.

- **Domains.** The list of redirect patterns allowed to sign in. Atlassian
  describes `http://localhost:*/**` and `http://127.0.0.1:*/**` as the entries
  that let local clients finish an OAuth sign-in, which an admin may keep or
  remove, and an **Allow Atlassian supported domains** switch an admin may turn
  off. If the entry from the table is missing, the admin adds it with **Add
  domain**. An `https://` address always needs its own entry; `http://` is
  accepted only for `localhost` and `127.0.0.1`.
- **Permissions.** Read, Write and Search, each allowed or blocked per app
  (Jira, Confluence and others). Allow the ones the agent should use.
- **Authentication.** OAuth 2.1 is the default and is what Kiro Crew uses. The
  API token switch does not affect it.
- **IP allowlist.** Managed elsewhere in Atlassian Administration, not on the MCP
  server page. If the organization uses one, MCP requests must come from an
  allowed address. Kiro Crew's requests to Atlassian leave from the machine that
  runs the gateway, so that machine's public address is the one to allow.
  Atlassian notes the consent page can still appear from a blocked address; the
  tool calls then fail.

**3. What the sign-in asks for (Kiro Crew).** The Atlassian card asks for
every scope Atlassian's server advertises, whether Kiro Crew, Kiro CLI or the
KAS engine runs the sign-in. That is 40 scopes, each shaped
`<verb>:<product>:agent-interface`, for example `read:jira:agent-interface`,
`write:jira:agent-interface`, `delete:jira:agent-interface` and
`manage:jira:agent-interface`, plus scopes for Confluence, Jira Service
Management, Bitbucket, Loom, Talent, Assets and more, and `offline_access`. The
card carries the `scopes_supported` list of
[Atlassian's resource document](https://mcp.atlassian.com/.well-known/oauth-protected-resource/v2/mcp)
as read on 2026-12-01. A connection made before the card named these keeps its
grant, which may lack Bitbucket: press **Disconnect**, then **Connect**, to get
a new one. Disconnect keeps a sign-in that another server entry for the same
address shares (the card says so), so sign that entry out as well. The scope verbs do not map one to one onto the Permissions tab: the
tab has Read, Write and Search, while the scopes also say `delete` and `manage`,
and Atlassian's docs do not say which permission governs those.

**4. When Atlassian refuses.** If Atlassian sends the sign-in back refused with
`access_denied`, the card says that either the consent was declined or the
organization's admin does not allow the connection, because that answer means
either. Whether an admin block arrives that way or on a page of Atlassian's own
has not been checked on a real organization. The exact messages Atlassian shows,
and what the admin changes for each, are in
[Troubleshooting](troubleshooting.md#atlassian-says-access-denied-your-organization-admin).

Atlassian's own pages: [Control Atlassian MCP server settings](https://support.atlassian.com/security-and-access-policies/docs/control-atlassian-rovo-mcp-server-settings/),
[Configure Atlassian MCP server permissions](https://support.atlassian.com/security-and-access-policies/docs/configure-atlassian-mcp-server-permissions/)
and [Available Atlassian MCP server domains](https://support.atlassian.com/security-and-access-policies/docs/available-atlassian-rovo-mcp-server-domains/).

## Health: what a row's badge means

Each row carries the result of a real handshake — Kiro Crew launches the stdio
command or calls the URL and sends an MCP `initialize`.

| Badge | Meaning | What to do |
|---|---|---|
| `ok` | The server answered and listed its tools | nothing |
| `needs_auth` | The server is working correctly and asking for a token | authorize it; this is **not** a failure |
| `error` | Reached and wrong: a bad command, a crash, a refused credential, a broken tool list | read the row's error text |
| `timeout` | No answer inside the budget | usually a cold package cache on first launch; re-probe once |
| `disabled` | You turned it off | nothing; it is never probed |
| `unknown` / `outdated` | No fresh reading yet | re-probe |

Results are cached, so a row you just fixed can keep reading stale until you re-probe
it. The panel names that step.

A remote server that answers with a challenge shows its sign-in in the same status:
**Sign in needed** (a challenge was seen and neither `kiro-cli`'s cache
nor the KAS vault holds a grant), **Signed in** (either one holds it), or **Not
verified** (the check could not tell). A server entry with `headers` reads **Not
verified** unless `kiro-cli` holds its grant: Kiro Crew does not send those headers
to the KAS engine as configured, so the vault entry's name cannot be worked out from
the entry. The KAS vault name follows the engine's own key format; if a KAS upgrade
changes that format, a signed-in server can read **Sign in needed** until Kiro Crew
catches up.

### Test

A connection's details have an owner-only **Check now** action, which is the only path
that asks the live runtime what the agent can actually see. It starts a promptless
session under the real agent, reads the MCP manager's status and the final tool
inventory, and answers one of three verdicts: **usable** (tools are exposed),
**no tools** (the server is up and the agent sees nothing from it — usually a server
that is configured but not mounted), or **failed**. It never invokes a tool, so it
cannot have a side effect on your account.

### The launch gates behind a curated card, L0 and L1

Two scheduled jobs are why a curated card claims to work. Neither runs on your
machine; both are why an entry got a card in the first place.

| Gate | Needs an account? | Asserts |
|---|---|---|
| **L0** | no | the vendor's published OAuth metadata still matches the baseline committed with the entry |
| **L1** | yes, one human consent click per provider, once | a grant that exists still works against the live endpoint |

L1's vocabulary is shaped by Kiro Crew holding no token: a tokenless request to a
healthy authorized server *correctly* gets a challenge, so that is its own verdict
rather than a failure. `PASS` and `GRANT_HELD` are green, `NEEDS_RECONSENT` means a
credential was actually refused and a human must re-approve, `FAIL` means reached and
wrong or unreachable, and `SKIPPED` means there was nothing to exercise — L1 never
starts a consent flow of its own. It also stops at listing tools and never calls one,
so no provider dispatch happens outside the governed, audited agent path.

## Tool aliases: why a tool's name may differ

Two MCP servers can ship the same tool name. Linear, Vercel and TickTick all expose
`list_projects`; Linear, GitHub and GitLab all expose `list_issues`; Atlassian,
Todoist and TickTick all expose `search` and `fetch`; Sentry, Figma and Railway all
expose `whoami`. An agent calls a tool by bare name, so the second server to mount
would shadow the first — one provider's tool becomes unreachable and the agent
silently calls the other one's.

Kiro Crew renames the collision instead. The pattern is always
`<provider>_<tool>`, and **every** claimant is renamed — none keeps the bare name, so
there is no "first one wins" to reason about:

```text
list_projects  →  linear_list_projects, ticktick_list_projects, vercel_list_projects
list_issues    →  github_list_issues, gitlab_list_issues, linear_list_issues
search         →  atlassian_search, gitlab_search, neon_search, ticktick_search, todoist_search
whoami         →  figma_whoami, railway_whoami, sentry_whoami
```

Renames are declared in the catalogue for these providers today — GitHub, Linear,
Vercel, GitLab, Atlassian, Neon, Todoist, TickTick, Sentry, Figma and Railway — and
only for the tools that actually collide. A server that is not the catalogue provider
gets no renames, whatever it calls itself.

**If you are an agent:** when a tool you expected is absent, check for the
`<provider>_<tool>` spelling before reporting the server broken, and call the tool
the inventory actually lists rather than the name the vendor's own documentation uses.

## Quarantine: a server that keeps failing

A single failed probe is routine — a cold package cache, a laptop that just woke, a
registry blip. So Kiro Crew counts **consecutive** failures instead, durably, and the
row reports the count. After **3** in a row the server is marked quarantined; change
the threshold with `agent.mcp_quarantine_after_failures`, and set it to `0` to turn
the feature off entirely.

Only `error` and `timeout` count. A status carrying no verdict is ignored rather than
counted either way — including `needs_auth`, because counting that would quarantine
every OAuth server you have not signed into yet. An `error` from a server that
started and answered its handshake with an error (an expired upstream sign-in, say)
is not counted either: the server is refusing, not hanging, so its row shows the
error and the next probe tries it again.

**Quarantine reports; it does not unmount.** The server stays configured and stays
mounted, and nothing writes `disabled` on your behalf — that key is your choice, and
a counter that flipped it would be indistinguishable from you having switched the
server off by hand.

A row with a failure on record also shows when the server last failed and the error
that check saved (left out when the row already shows the same error). When the error
has a shape Kiro Crew knows, a one-line fix hint follows: install the command or fix
its `PATH`, check the key or token the server was refused with (HTTP 401 or 403), add
the environment variable it names, or check that it starts on this computer after a
timeout. One successful check clears the record, and these lines go with it.

To clear one: fix the underlying problem. If the fix changes how the server starts
(its command, arguments, environment or URL, as an update to a new version path
does), nothing else is needed: the next check tries the new setup, and one success
clears the quarantine. If you fixed it some other way, use the row's reset control.
It clears the counter as well as the flag, so a reset server does not sit one failure
away from crossing again. Resetting a server with nothing on file reports that rather
than claiming success.

**If you are an agent:** a quarantined server means the tool you want has been
unreachable for several consecutive checks, so retrying the same call is unlikely to
help. Say which server is quarantined and what its last error was, and offer the
reset control — do not edit the user's MCP config to work around it.

## Sharing MCP servers across chats

Each chat normally launches its own MCP server for every stdio server. **MCP
Management**, at the top of **MCP Servers** above the server list,
lets all your chats use one copy of a server instead, which saves memory when many
chats are open. A shared copy runs outside each chat's sandbox, with your access, so
share a server only if you added it yourself and its command is what you expect.

A shared copy still works in each chat's own folder. A relative folder argument,
such as `repo_path`, points into the calling chat's folder, and a required one left
out is filled with it. When the server asks for its roots, Kiro Crew answers with the
folders of the dashboard chats using it. A browser server that can open a tab per
caller gives each chat its own tab; one that drives a single page keeps one copy
per chat. All these chats are yours, so a shared server that reads files can read
any of their folders. With Shared Crew on, or when a messaging, cron or terminal
chat uses the server, a server that asks for its roots keeps one copy per chat.

**Turn on MCP server sharing** is the switch on the
**Share MCP servers across chats** card at the top of the page
(`mcp_gateway.enabled`). The card's diagram
shows the difference: off, each chat launches its own MCP server; on, all chats
use one. A link can open the card directly at
`/capabilities?tab=mcp-servers&view=sharing#mcp-sharing`. Turning it on asks first and lists every server it will
share: the ones you turned on by hand, plus the shareable ones nobody chose for. It
never turns on a server you turned off by hand, a server that hands out
credentials, or one that still needs your approval. **Memory now** and **Memory with
sharing** show what the MCP servers use, to the crew owner only. Chats that are
already open keep their own copies until you reload them: the banner under the
switch offers to reload them, and skips a chat that is busy.

When servers need your approval, the card **Share N MCP servers across chats?**
counts them: until you approve, each chat launches its own MCP server.
**Review and approve** opens them in a dialog, each with **Share across chats**
(one server runs for all chats, outside their sandbox) and **Don't share** (it
keeps running inside each chat). There is no approve-all. Check **Always trust
changes to this server** before approving to keep it shared when its command,
arguments or environment change later; unchecked, any such change asks again.
The choice is per server and shows on its row in the **Sharing** view while
the row's launch is approved: unchecking it there takes it off, and checking it
again turns it back on. Stopping sharing, or removing the server, drops it.

The **Sharing** view, beside **Servers** under the card, holds the rest. In
**Per-server sharing**, each row has a switch in
the **Share** column, named **Enable MCP sharing** (`mcp_gateway.stub_servers`,
which [MCP Apps](mcp-apps.md) calls routing). Turning it on reads the command the
server runs and approves exactly that launch; the row's **Details** shows it, with
env names only, never a secret value. A row's switch takes effect at once and can
restart your open chats. A busy chat restarts when its reply ends, and calls running on
other servers go on. The page says so above the rows. If
the change cannot go live, the page asks you to restart Kiro Crew. When a server's PATH
changes, Details names the folders added and removed. A row's state is one of:

| State | Meaning |
|---|---|
| **shared** | All new chats use one copy |
| **direct** | Each chat launches its own MCP server. A row with Share on also reads **direct** while the switch at the top is off, when its env names a vault secret, or when it needs a setting each chat keeps. On kiro-cli the server's [MCP Apps](mcp-apps.md) need Share on, whatever the switch at the top says; with Share off they show as plain text. On KAS the engine renders them with Share off too |
| **Can't share** | It has no stdio pipe, it hands out credentials, or its command cannot be approved here, such as when too many agents start it with different settings (the row names the limit and the way back) |
| **Paused · command changed** | Its command or settings changed since you approved it, so it runs inside each chat until you press **Approve update** |
| **Paused · not approved yet** | It was added in a config file and never approved here; **Share across chats** shares it |

A paused row has no switch. It offers its approve button and **Don't share this
server**, which takes the mark off and approves nothing. A row that cannot share
but still carries a mark has **Remove** in place of a switch, which takes the mark
off. **Enable all shareable** lists the servers it would share by name, and shares
them only when you confirm.

**Pre-install npm servers** installs each server started with `npx` (or
`npm exec`) that has Share on and is not paused, ahead of time, so a chat starts it
without a download or a registry lookup. A server whose version is not pinned to an
exact number is checked for a newer one every
`mcp_gateway.resolve_once_refresh_hours` (24 by default). **Update now** checks all
of them immediately, pinned or not. A server that fails to pre-install starts the
way it always did.

**Sharing assessment** is read-only: what Kiro Crew observed about each server, and
whether that argues for or against sharing it. Nothing on it changes anything; the
switches are under **Per-server sharing**. A server can read as not measured
until Kiro Crew measures it. The button measures the local servers in the list that are
switched on. It leaves out one whose env names a vault secret, and one only another agent declares. A
measurement compares how a server answers two different callers when they connect. It runs no
tool, so it cannot see what a tool call would keep. Measured and no objection found are
therefore normal results, and sharing stays your choice.

## Behind enterprise MCP governance

If your organization runs an enterprise MCP registry, a server can be configured
correctly here and still refuse to connect, because the registry — not Kiro Crew —
decides which servers a host may launch. That needs two halves, and both are
required: declaring registry mode on the Kiro Crew side, and having an administrator
allow-list the servers. The walkthrough, including central policy distribution across
hosts, is in
[Kiro Crew behind enterprise MCP governance](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/enterprise-mcp-governance.md)
— a contributor document in the repository, not part of this installed package.

The longer walkthrough for one stubborn remote OAuth server, including the operator
keystone for an identity provider Kiro Crew does not recognize, is in
[Connecting a remote / OAuth MCP server](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/connecting-remote-oauth-mcp-server.md).

## Related docs

- [MCP Apps](mcp-apps.md): rendering an MCP tool's interactive output in chat instead
  of a wall of JSON
- [Secrets vault](secrets-vault.md): credentials encrypted on disk and refused to the
  agent
- [Blocked commands](blocked-commands.md): why a read or a command was refused, and
  what the agent is told to do instead
- [Troubleshooting](troubleshooting.md): the shorter "MCP tools not working" checklist
- [Configuration](configuration.md): the config file, the warm pool, and environment
  variables
