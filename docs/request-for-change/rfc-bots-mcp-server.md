---
title: Serve the person's Bots to MCP clients outside Kiro Crew (kirocrew mcp serve)
summary: "Nothing on main. [#49026](https://github.com/kirodotdev/KiroCrew/pull/49026) builds it with the local grant this document names; acceptance requested from a maintainer. Verified at `7b9c5082c3`: a local grant that holds `bots:chat` and `responses:write` runs a turn with a Bot of its grant on `POST /v1/responses` (`dashboard/crew_api_grant_turn.py`), and the grant lists its Bots and reads its own turns and their approvals, but no MCP server offers a Bot to a client outside Kiro Crew: `kirocrew mcp` has only `reload` (`cli_parser_gateway.register_mcp_parser`)."
status: in-progress
author: jingchaodev, with Kiro Crew
created: 2026-12-08
last-audited: 2027-01-01
audited-at: 651fbaa82c
doc-pr: 49021
implementation-prs: [49026]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Serve the person's Bots to MCP clients outside Kiro Crew

**Status:** in-progress. A maintainer's approval of this document's pull request
is the design sign-off for the code. The code is
[#49026](https://github.com/kirodotdev/KiroCrew/pull/49026) at `a50163f49e77`. It
signs in with the local grant of section 5.1.
Nothing of it is on main. Code read at main `651fbaa82c`. Where this document and
main's code differ, main's code wins.

## 1. Summary

`kirocrew mcp serve` is a stdio MCP server that an MCP client outside Kiro Crew,
such as Kiro CLI or Claude Code, starts from its own MCP config. It has three
tools: `list_bots`, `ask_bot` and `get_reply`. It signs in with a local grant
that the owner approves. The grant holds `bots:chat`, `responses:write` and
`conversations:read` for the Bots the owner picks. Each tool is a call to the
running gateway's Crew API with that grant, over routes that already serve it.
The server opens no listener and adds no route, credential kind or config key.

## 2. Problem

- A Bot is reachable from the dashboard, from a messaging channel, and from the
  Crew API over HTTP. `POST /v1/responses` runs a turn for the owner, and for a
  local grant that holds `bots:chat` with a Bot of that grant
  (`crew_api_responses`, `crew_api_grant_turn`).
- An MCP client outside Kiro Crew has no tool to reach a Bot. A person in Kiro
  CLI or Claude Code switches to the dashboard, or writes HTTP calls by hand with
  the owner's session bearer that `kirocrew token --bearer` prints
  (`cli_server_requests._token`).
- On main, `kirocrew mcp` has one action, `reload`
  (`cli_parser_gateway.register_mcp_parser`). Every Kiro Crew MCP server is
  started by Kiro Crew for its own sessions (`docs/architecture/mcp.md` § Server
  and tool inventory).
- No other issue or pull request in this repository covers it. Searched on
  2026-12-09 with `mcp serve bots`, `bots mcp server kiro cli`,
  `mcp server claude code bots` and `kirocrew mcp serve`, open and closed: only
  this document's pull request and #49026 match.

## 3. Goals

- An outside MCP client lists the person's Bots, sends one a message, and gets
  the reply, also when the Bot works for many minutes.
- The person sees each of these turns in the dashboard and answers its tool
  approvals there.
- The client reaches only the Bots the owner picked, through the three scopes of
  its grant, and the owner can pause the grant or revoke it.

## 4. Non-goals

- A remote MCP transport (HTTP or SSE) or access from another computer.
- Answering a tool approval from the client.
- Use from inside Kiro Crew. Bots keep `select_crew`, `route_crew` and the
  session tools.
- Any change to a Crew API turn: its session, title and retention stay as they
  are.

## 5. Design

### 5.1 Shape: stdio, a client of the Crew API with a local grant

| Part | Design |
|---|---|
| Process | The client starts `kirocrew mcp serve --bot NAME`, with `--bot` once for each Bot it may ask. It talks MCP on stdio through `run_mcp_stdio_loop`. With no `--bot`, each tool answers an error that asks for one. |
| Credential | A local grant (`local_authorization`) that holds `bots:chat`, `responses:write` and `conversations:read`, and the Bots named with `--bot` that the owner gives it. The server asks for it on `GET /oauth/authorize` with PKCE S256, a loopback `redirect_uri` and `Accept: application/json`. It asks again every `interval` seconds until the owner answers, takes the one-time code from the `Location` of the gateway's redirect without following it, and exchanges the code on `POST /oauth/token`. It never asks for the owner's bearer. The owner answers with `kirocrew grants` (A1), and the credential stays in memory only (B1, section 11). |
| What the grant reaches | `GET /v1/crew/bots` lists only the grant's Bots, and `POST /v1/responses` runs a turn only with one of them (`crew_api_grant_turn.admit`); any other name is `404 model_not_found`. A turn needs both `responses:write` and `bots:chat`. The grant reads only its own turns and conversations, and the approvals its turns wait on (`crew_api_response_reads`, `crew_api_conversations`, `crew_api_public_approvals`). Every route outside `crew_api_auth.APP_SERVED_ROUTES`, the Owner tier included, refuses the grant. |
| Token life | The access token lasts 5 minutes, and the refresh token rotates on each use. One lock makes each refresh. The server refreshes when the access token has under 30 s left (`REFRESH_EARLY_SECS`), and once more after a `401 invalid_token` unless another request already did, since a rotated-out refresh token sent again revokes the grant. A `401 token_revoked` or a `403 grant_paused` is answered as an error in the gateway's words. |
| Transport | Loopback TCP to this install's gateway. The peer on the connection is proven to be that gateway before a token is written (`loopback_http.tcp_verified_urlopen` with `cli_server_peer._connected_peer_verdict`), so a listener that took the port gets no token. Not the dashboard's unix socket: the OAuth routes and an app credential are accepted only from a loopback address (`origin.is_direct_local_request`), and aiohttp gives a unix-socket request an empty `request.remote`. |
| HTTP client | Its own small client on the standard library, like the CLI commands that call the gateway today. Core does not depend on `kirocrew-client` (section 10). |
| Routes | Three OAuth routes (`/oauth/authorize`, `/oauth/token` and `/oauth/revoke`, in `routes/local_authorization`), and `GET /v1/crew/bots`, `POST /v1/responses` and `GET /v1/responses/{response_id}`, which are in `APP_SERVED_ROUTES` on main. |
| Added | One CLI action with a repeatable `--bot`, two modules (`mcp_serve.py` for the server and its tools, `mcp_serve_grant.py` for the grant), three tools. No listener, route, credential kind or config key: a local grant is the Crew API's delegated credential (`rfc-crew-api.md` § 1). The answers to section 11 add nothing more in phase 1: `kirocrew grants` is on main, and the server keeps nothing on disk. |

### 5.2 Tool contract

| Tool | Arguments | Answer |
|---|---|---|
| `list_bots` | none | One line per Bot of the grant: its name (the `model` value), busy or idle, and its description. Reads `GET /v1/crew/bots` page by page, up to 1,000 Bots, and says when there are more. It keeps each name whole, the status to 20 characters and the description to 200; past the tool-reply cut it leaves whole rows out and says how many. |
| `ask_bot` | `bot`, `message`, optional `conversation` (`conv_` id) | Runs `POST /v1/responses` with the Bot's name as `model` and `stream: true`. It waits up to 90 s, and answers the reply, or "The Bot is still working" when the wait runs out. |
| `get_reply` | `response_id` (`resp_` id) | Waits up to 90 s more for a running turn this process holds, or reads a turn that ended with `GET /v1/responses/{response_id}`. |

- Each answer starts with lines a client can read: `bot:`, `response_id:`,
  `dashboard:` (the turn's session, `resp-g-<hex>` for a grant's turn,
  `crew_api_app_turn.GRANT_SLOT_PREFIX`) and `conversation:`, then the reply. A
  tool response over `MAX_RESPONSE_LEN` is cut at the tail, so a long reply keeps
  these ids. Passing the conversation id to `ask_bot` continues that
  conversation, so the gateway gives the turn the earlier turns as context.
- An answer that is an error starts with `Error:`, with any id lines after it,
  and the server marks it as an MCP tool error. A refusal is given in the
  gateway's own words (#49026 makes `loopback_http.http_error_reason` read a Crew
  API refusal's nested `error.message` and `error.code`, and it still reads an
  OAuth error's flat `error` string).
- `ask_bot` and `get_reply` wait as a `DeferredTool`, so they hold no worker,
  and a client can ask two Bots at once.
- An `ask_bot` call sends its turn at its first step, which the stdio loop runs
  only once it has parked the call. So a call the loop turns away (a full
  parked-call table) has sent nothing, and the loop's answer to try again holds.
  A call the client cancels stops a turn the gateway has not started yet.

### 5.3 Long turns and turns heavy on tool calls

- 90 s is under the 120 s that many MCP clients allow one tool call. A client
  calls `get_reply` again until the turn ends.
- `POST /v1/responses` stops a turn whose caller has closed the connection
  (`crew_api_responses._answer`, `_client_gone`), a grant's turn too. So a thread
  in the server starts each turn and holds its stream until the turn ends. The
  turn stops when the client stops the server, for example when the person quits
  Kiro CLI.
- The stream's read deadline is longer than any turn may run:
  `CHAT_TURN_TIMEOUT_MAX` (24 h, the most `agent.chat_turn_timeout_secs`
  allows) plus 60 s. The gateway ends every turn by that ceiling.
- The OAuth calls and the JSON reads keep a 60 s deadline. The thread, not the
  tool call, waits for the gateway to start the turn, so a slow gateway holds no
  tool call. A turn that starts only after the call has stopped waiting, with no
  `response_id` given to the client, is stopped at once: the thread closes its
  stream.

### 5.4 Where the person sees the turn

The gateway runs each turn in a session of its own, `resp-g-<hex>` for a grant's
turn (`crew_api_responses._run`). The dashboard's Sessions list shows it while it
runs, and Older Sessions shows it once it has ended, titled by the message. The
turn runs as the Bot, in the memory mode the grant's memory setting names
(`crew_api_app_turn.session_memory_mode`): `read`, the default, reads the Bot's
memory and writes none; `none` neither reads nor writes it; `read_write` is an
ordinary session. Its prompt is the app's text: its first word runs no dashboard
command, and its `@prompt` and `$skill` mentions stay text
(`crew_api_app_turn`).

## 6. Trust model

- **Who can call.** A process that holds the grant's credential. The credential
  reaches every route that `crew_api_scopes.ROUTES` opens to its three scopes
  within `crew_api_auth.APP_SERVED_ROUTES`. Beyond the routes the three tools
  call, it can create, change and delete its own conversations
  (`DELETE /v1/conversations/{conversation_id}`), cancel its own turns, upload
  files and delete its own files, and read its own conversations with their
  items and events, its own turns' input items and the approvals its turns wait
  on. It can also read
  the routes any credential reads: `/v1/models`, `/v1/crew/capabilities`,
  `/v1/crew/info` and `/v1/crew/grant`. No tool calls any of those extra routes.
  The owner can pause the grant, take Bots out of it or revoke it (`PATCH` and
  `DELETE /v1/crew/owner/grants/{grant_id}`). A paused
  grant is answered `403 grant_paused` on every route but `GET /v1/crew/grant`
  (`crew_api_auth.PAUSED_SERVED_ROUTES`). Pausing or revoking a grant stops the
  turns it is running (`crew_api_response_cancel.stop_turns_of_grant`).
- **Approvals.** Every tool call of an `ask_bot` turn waits for the owner's
  answer: the turn takes none of the gateway's auto-approvals
  (`crew_api_app_turn`), and the `bots:chat` notice the owner is shown says so
  (`local_authorization.BOTS_CHAT_NOTICE`). A `json_schema` turn, which `ask_bot`
  never asks for, has its own `submit_result` call approved without the owner
  (`crew_api_structured_output.approve_result_call`). The person answers in the
  dashboard.
  The grant cannot answer an approval: the Owner approval routes refuse it, and
  `POST /v1/crew/approvals/{approval_id}/decision` takes only an embed credential
  (`crew_api_scopes.ROUTES`). The server reads no approvals. When a wait runs
  out, the answer keeps the turn's ids and says the Bot may be waiting for an
  approval in the Kiro Crew dashboard, so the client can tell the person.
- **Governance.** The turn runs through the same `_run_chat` as every Crew API
  turn, so fair admission, tool approvals and the PreToolUse gate apply as they
  do to any chat. A grant's turn also has no person, owner or channel origin and
  runs with the actor `app` (`_directive_user_origin` is false for it in
  `crew_api_responses._run`). Nothing in the server changes that.
- **Not inside Kiro Crew.** Two guards, each independent of the other:
  - A process that a Kiro Crew gateway started (`KIROCREW_SPAWNED`) lists no
    tools and says so on stderr. Kiro CLI users add servers to the Kiro global
    `~/.kiro/settings/mcp.json`, and Kiro Crew merges that file into its own
    agent (`docs/architecture/mcp.md` § Config file hierarchy). Without this
    guard, a Kiro Crew session would start a copy of this server. A Bot reaches
    another Bot through `select_crew`, `route_crew` and the session tools.
  - No process gets a credential until the owner approves its grant request, and
    a grant cannot answer one (`LocalAuthorization.decide`). An agent's shell in
    a sandbox cannot get the owner's sign-in to approve one either:
    `/api/token/local` refuses it with `member_owner_token_refused`
    (`local_secret_routes.api_token_local`). In phase 1 the server keeps no
    credential between runs (B1, section 11), so there is none for an agent to
    read.
- **Audit.** The OAuth routes write `local_auth.*` rows
  (`routes/local_authorization`), and token auth writes a row for each Crew API
  request that carries the grant (`crew_api_auth`). Each tool call writes a
  tool-invocation row with redacted arguments (`call_tool_with_logging`).

### 6.1 The per-process turn threads and mcp.md's statelessness rule

`docs/architecture/mcp.md` § MCP tools MUST be stateless forbids per-caller state
in a managed server's process, because one such process serves many sessions:
the pooled backend, and a sub-agent in its parent's process tree. That case does
not arise here:

- Kiro Crew never runs this server for its sessions. A copy that Kiro Crew starts
  lists no tools (section 6).
- One stdio process serves the one client that started it. The grant's tokens
  and the turns it holds are that client's.
- No module global holds the state. The tokens and the turns live on the one
  server object the process makes. It holds a turn only while the turn's stream
  is open.
- The turn record that lasts is the gateway's own. A turn this process does not
  hold is read back with `GET /v1/responses/{response_id}`, by the same grant.
  In phase 1 a new run of the server holds a new grant (B1, section 11), so it
  reads only the turns it started.

## 7. Phases and exit criteria

Phase 1 is the code pull request. It is done when these hold:

- `kirocrew mcp serve` lists `list_bots`, `ask_bot` and `get_reply`, and lists
  none with `KIROCREW_SPAWNED=1` (`test_mcp_serve.py`).
- While it serves a client, the server signs in with a local grant that holds
  `bots:chat`, `responses:write` and `conversations:read`, and never holds the
  owner's bearer.
- `list_bots` lists only the grant's Bots, and `ask_bot` with any other Bot is
  answered the gateway's `404 model_not_found`.
- `ask_bot` returns a Bot's reply, and a second `ask_bot` with the conversation
  id continues the conversation.
- A turn past the wait is answered "still working" with its `response_id` and
  a line that it may be waiting for an approval in the dashboard, and
  `get_reply` then returns the reply.
- A turn whose stream is silent for as long as a turn may run still brings its
  reply.
- A paused grant and a revoked one are answered as errors in the gateway's words.
- The owner approves the grant with `kirocrew grants` (A1), and the server keeps
  it in memory only and gives it up at exit (B1, section 11).
- A real Kiro CLI starts the server from its MCP config, lists the Bots and asks
  one, against an isolated gateway.

A later phase can keep the grant in the OS keyring (B3, section 11). On macOS
and Windows that needs keyring adapters that core does not have yet.

## 8. Backward compatibility

Compatible. The change adds a CLI action and its tools. `kirocrew mcp reload`
and every route behave as before. It adds no config key, and a `git revert`
removes the code. In phase 1 the server keeps nothing on disk (B1, section 11).

## 9. Security considerations

- The server holds a local grant, not the owner's bearer. A client reaches the
  Bots the owner picked, through three scopes, and nothing on the Owner tier.
  The owner can pause or revoke the grant.
- Every tool call of the turns `ask_bot` starts waits for the owner's answer,
  and no tool here can answer an approval.
- A token is written only after the peer on that connection is proven to be this
  install's gateway.
- The server opens no port. It reaches the gateway on loopback TCP, and it does
  not follow the redirect to its `redirect_uri`, so no listener is needed there.
- In phase 1 the server keeps no credential between runs (B1, section 11). A
  credential a later phase keeps in the OS keyring (B3) is a secret of this
  machine: a process that reads it can use the grant until it expires or is
  revoked.
- Prompt injection: a client's model can be steered to ask a Bot something. The
  Bot's tool calls each wait for the person's answer in the dashboard, and no
  tool here can answer an approval.

## 10. Alternatives considered

- **The owner's session bearer** (`/api/token/local?kind=session`, what
  `kirocrew token --bearer` prints). It needs no approval step. Not chosen: it
  gives the client the owner's whole reach over the Crew API, the Owner tier
  included.
- **The Python client `kirocrew-client`** (`packages/kirocrew-client-py`) for the
  HTTP calls. Not chosen for now: core does not depend on it. It is not in
  `setup.cfg`, nothing under `src/` imports it, and it needs `pydantic`, which
  core does not install. The server keeps its own small client and moves to
  `kirocrew-client` once that package is published.
- **A remote MCP endpoint on the gateway.** It needs a new route and its own
  authentication, and it reaches past this computer. Out of scope.
- **An app in its own repository.** The server proves the gateway peer with
  `cli_server_peer`, which lives in core. It has no manifest, page or app
  backend, so the no-built-in-apps rule does not apply: it is a CLI action, like
  `kirocrew token`.
- **One `ask_bot` that waits for the whole turn.** A turn longer than the
  client's tool-call limit would fail, and with it the person's wait.

## 11. Open questions

None. Both were settled in review on this document's pull request. Each keeps
the options it was chosen from, and each option names the code it rests on.

### A. How does the owner approve the grant from a terminal, with no dashboard open?

**Settled: A1.** The owner answers the request with `kirocrew grants`, which is
on main. A2 needs a credential kept between runs, which phase 1 does not keep
(B1), and A3 needs a consent page that main does not have.

`GET /oauth/authorize` never grants by itself. It answers `202` with
`request_id`, `user_code`, `expires_at` and `interval`, and the request waits 10
minutes (`REQUEST_TTL_SECS`, a proposal in `rfc-crew-api.md` § 8). Only the host
owner answers it, on `POST /v1/crew/owner/grant-requests/{request_id}/decision`
(`crew_api_grant_requests`), and `bots:chat` and each Bot are given only when the
decision names them (`docs/reference/crew-api/owner-consent.md`).

| Option | What it is | The code behind it |
|---|---|---|
| A1. An owner command in the CLI (chosen) | The person runs `kirocrew grants requests`, then `kirocrew grants approve <request_id>` in a terminal while the server waits, naming the three scopes with `--scope` and each Bot with `--bot`, and types the `user_code` the server shows in its tool answers. | On main since #50192 (`cli_grants.py`), on the Owner routes (`crew_api_grant_requests`). With no `--scope`, `approve` gives every scope asked for except `bots:chat`, and with no `--bot` it gives no Bot. It signs in as `kirocrew token` does, needs an interactive terminal, refuses an agent session's shell, and asks for the code the app shows. Every local app can use it, not only this server. |
| A2. A one-time setup step | A step the person runs once, for example `kirocrew mcp serve --setup`. It asks for the grant, names the Bots, approves its own request with the owner's sign-in, and keeps the credential. | The same Owner route, called right after the request, so nothing waits on the 10-minute window. It works only with a kept credential (B2 or B3). The setup process holds the owner's bearer for that one call; the serving process never holds it. |
| A3. The dashboard consent page | The person approves the request in the dashboard, where they answer tool approvals. | `rfc-crew-api.md` § 8 plans the page, and no page answers a request on main: the authorization metadata names only `owner_api` in `crew_consent_modes` (`routes/local_authorization.oauth_metadata`). It needs the dashboard open once per grant. |

### B. Where does `mcp serve` keep the grant's credential between runs?

**Settled: B1 in phase 1, then B3 in a later phase. B2 is dropped.** A refresh
token in the data home can be read by any agent shell that can read the data
home, and that would undo the guard of section 6 that no process gets a
credential until the owner approves its grant request.

What lasts is the refresh token: the access token lives 5 minutes. The gateway
keeps no refresh token, only a counter (`local_authorization`). A
refresh token rotates on each use, and a rotated-out token that comes back
revokes the grant (`LocalAuthorization.refresh`). So two `mcp serve` processes
that share one kept token, for example two Kiro CLI windows, revoke their grant,
unless they refresh under one lock and read the token again, or each holds a
grant of its own. A refresh token also ends after 24 hours unused and 7 days in
all (`REFRESH_IDLE_SECS`, `REFRESH_MAX_SECS`, proposals in `rfc-crew-api.md`
§ 8), so the owner approves again at least once a week.

| Option | What it is | The code behind it |
|---|---|---|
| B1. Memory only (phase 1) | Each run asks for a new grant at its first tool call, and the server gives it up at exit (`POST /oauth/revoke`). | Nothing is on disk, so nothing needs a fence. An MCP client starts a stdio server with each of its sessions, so the owner approves once per session, and at most 5 requests wait per `client_id` (`MAX_PENDING_PER_CLIENT`). A grant reads only the turns and conversations it started (`crew_api_response_reads`, `crew_api_conversations`), so a new grant cannot read an earlier run's `response_id` or continue its conversation. |
| B2. A file in the data home (dropped) | The refresh token and the grant id in one owner-only file under a new crew-home leaf. | Every crew-home leaf needs one sandbox disposition (`sandbox_leaves.py`, pinned by `test_sandbox_governance_mask.py`). `member-records/`, which holds the grants, is HIDDEN, and this leaf would be HIDDEN for the same reason. A file is not bound to the OS login, which is why `connected_computers.local_store` seals its secrets a second time. |
| B3. The OS keyring (a later phase) | The refresh token in the OS credential store. | Core's only keyring adapter is `connected_computers.protected_store`, the Linux Secret Service through `secret-tool`. It fails closed on every other platform, macOS and Windows included, with no file fallback. B3 needs new adapters there, or the server keeps no grant on those platforms. |
