---
title: Serve the person's Bots to MCP clients outside Kiro Crew (kirocrew mcp serve)
status: in-progress
author: jingchaodev, with Kiro Crew
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 3cf2d13c2b
doc-pr: null
implementation-prs: [49026]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Serve the person's Bots to MCP clients outside Kiro Crew

**Status:** in-progress. A maintainer's approval of this document's pull request
is the design sign-off for the code. The change is built in
[#49026](https://github.com/kirodotdev/KiroCrew/pull/49026), at `290f8ba55e`;
nothing of it is on main. Code read at main `3cf2d13c2b`. Where this document and
the code differ, the code wins.

## 1. Summary

`kirocrew mcp serve` is a stdio MCP server that an MCP client outside Kiro Crew,
such as Kiro CLI or Claude Code, starts from its own MCP config. It has three
tools: `list_bots`, `ask_bot` and `get_reply`. Each tool is a call to the running
gateway's Crew API as the machine owner, over the routes that already serve the
owner. The server opens no listener and adds no route, credential kind, grant or
config key.

## 2. Problem

- A Bot is reachable from the dashboard, from a messaging channel, and from the
  Crew API over HTTP. `POST /v1/responses` runs a turn for the owner, and
  `kirocrew token --bearer` prints the owner's session bearer for such a client
  (`docs/reference/crew-api/README.md`, `cli_server_requests._token`).
- An MCP client outside Kiro Crew has no tool to reach a Bot. A person in Kiro
  CLI or Claude Code switches to the dashboard, or writes HTTP calls by hand.
- On main, `kirocrew mcp` has one action, `reload`
  (`cli_parser_gateway.register_mcp_parser`). Every Kiro Crew MCP server is
  started by Kiro Crew for its own sessions (`docs/architecture/mcp.md` § Server
  and tool inventory).
- No issue or pull request in this repository covers it. Searched on 2026-12-07
  with `mcp serve bots`, `bots mcp server kiro cli` and
  `mcp server claude code bots`, open and closed.

## 3. Goals

- An outside MCP client lists the person's Bots, sends one a message, and gets
  the reply, also when the Bot works for many minutes.
- The person sees each of these turns in the dashboard and answers its tool
  approvals there.
- What the client can do is what the owner's bearer already does from the same
  process. Nothing gives a caller more than that.

## 4. Non-goals

- A remote MCP transport (HTTP or SSE) or access from another computer.
- A delegated grant that scopes a client to some Bots (section 10).
- Answering a tool approval from the client.
- Use from inside Kiro Crew. Bots keep `select_crew`, `route_crew` and the
  session tools.
- Any change to a Crew API turn: its session, title and retention stay as they
  are.

## 5. Design

### 5.1 Shape: stdio, a client of the owner-only Crew API

| Part | Behaviour at `290f8ba55e` |
|---|---|
| Process | The client starts `kirocrew mcp serve`. It talks MCP on stdio through `run_mcp_stdio_loop` (`mcp_serve.run_mcp_server`). |
| Credential | The session bearer that `kirocrew token --bearer` prints: `/api/token/local?kind=session` with the local secret, for 1 h. It is asked for again once after a `401`: it ended, or `kirocrew logout` revoked it. |
| Transport | Every request goes through `cli_server_peer._owner_verified_secret_urlopen`, so the local secret and the bearer are written only to a peer proven to be this install's gateway, over its unix socket or loopback TCP. |
| Routes | `GET /v1/crew/bots`, `POST /v1/responses`, `GET /v1/responses/{response_id}` and `GET /v1/crew/approvals`. All of them exist on main and are served to the owner. |
| Added | One CLI action, one module, three tools. No listener, route, credential kind, grant or config key. |

### 5.2 Tool contract

| Tool | Arguments | Answer |
|---|---|---|
| `list_bots` | none | One line per Bot: its name (the `model` value), busy or idle, and its description. Reads every page of `GET /v1/crew/bots`. |
| `ask_bot` | `bot`, `message`, optional `conversation` (`conv_` id) | Runs `POST /v1/responses` with the Bot's name as `model` and `stream: true`. It waits up to 90 s, and answers the reply, or "The Bot is still working" when the wait runs out. |
| `get_reply` | `response_id` (`resp_` id) | Waits up to 90 s more for a running turn this process holds, or reads a turn that ended with `GET /v1/responses/{response_id}`. |

- Each answer starts with lines a client can read: `bot:`, `response_id:`,
  `dashboard:` (the turn's session, `resp-<hex>`) and `conversation:`, then the
  reply. A tool response over `MAX_RESPONSE_LEN` is cut at the tail, so a long
  reply keeps these ids. Passing the conversation id to `ask_bot` continues that
  conversation, so the gateway gives the turn the earlier turns as context.
- An answer that is an error starts with `Error:`, with any id lines after it,
  and the server marks it as an MCP tool error. A refusal is given in the
  gateway's own words (`loopback_http.http_error_reason`, which also reads the
  Crew API's nested error body).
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
  (`crew_api_responses._answer`, `_client_gone`). So a thread in the server
  starts each turn and holds its stream until the turn ends. The turn stops when
  the client stops the server, for example when the person quits Kiro CLI.
- The gateway writes a keepalive only after 15 s with no new row. While a Bot
  makes tool calls without reply text, every tool row wakes it and nothing is
  written. So the stream's read deadline is longer than any turn may run:
  `CHAT_TURN_TIMEOUT_MAX` (24 h, the most `agent.chat_turn_timeout_secs`
  allows) plus 60 s. The gateway ends every turn by that ceiling.
- The token mint and the JSON reads keep a 60 s deadline. The thread, not the
  tool call, waits for the gateway to start the turn, so a slow gateway holds no
  tool call. A turn that starts only after the call has stopped waiting, with no
  `response_id` given to the client, is stopped at once: the thread closes its
  stream.

### 5.4 Where the person sees the turn

The gateway runs each turn in a session of its own, `resp-<hex>`
(`crew_api_responses._run`). The dashboard's Sessions list shows it while it
runs, and Older Sessions shows it once it has ended, titled by the message. The
turn runs on the Bot's memory store and workspace, like a chat opened from the
agent picker, with no worker (`src/kiro_crew/docs/crew-members.md` § Where you can
pick a Bot).

## 6. Trust model

- **Who can call.** A process the token route admits: loopback or a
  same-principal unix peer, with the local secret, and a process the gateway
  verifies as the local owner (`core_local_token.api_token_local`). It is the
  same process that can run `kirocrew token --bearer` and an HTTP client today.
  An agent's shell in a sandbox is refused there, as it is today.
- **Approvals.** The person answers a tool approval in the dashboard. No tool
  calls `POST /v1/crew/owner/approvals/{approval_id}/decision`. When a wait runs
  out, the server reads `GET /v1/crew/approvals?conversation=` and names the
  pending tools, so the client can tell the person.
- **Governance.** The turn runs through the same `_run_chat` as every Crew API
  turn, so fair admission, tool approvals and the PreToolUse gate apply as they
  do to any chat. Nothing in the server changes that.
- **Not inside Kiro Crew.** A process that a Kiro Crew gateway started
  (`KIROCREW_SPAWNED`) lists no tools and says so on stderr. Kiro CLI users add
  servers to the Kiro global `~/.kiro/settings/mcp.json`, and Kiro Crew merges
  that file into its own agent (`docs/architecture/mcp.md` § Config file
  hierarchy). A `POST /v1/responses` turn runs with the person's authority over
  session directives (`_directive_user_origin=True` in
  `crew_api_responses._run`), so a Bot must not start such turns through this
  server.
- **Audit.** Each request writes the peer proof's rows (`mcp_serve_token`,
  `mcp_serve_crew_api`), and each tool call writes a tool-invocation row with
  redacted arguments (`call_tool_with_logging`).

### 6.1 The per-process turn threads and mcp.md's statelessness rule

`docs/architecture/mcp.md` § MCP tools MUST be stateless forbids per-caller state
in a managed server's process, because one such process serves many sessions:
the pooled backend, and a sub-agent in its parent's process tree. That case does
not arise here:

- Kiro Crew never runs this server for its sessions. A copy that Kiro Crew starts
  lists no tools (section 6).
- One stdio process serves the one client that started it. The bearer and the
  turns it holds are that client's.
- No module global holds the state. The bearer and the turns live on the
  `BotsServer` object that `run_mcp_server` makes. It holds a turn only while
  the turn's stream is open.
- The turn record that lasts is the gateway's own. A turn this process does not
  hold is read back with `GET /v1/responses/{response_id}`.

## 7. Phases and exit criteria

One phase, the code pull request. It is done when these hold:

- `kirocrew mcp serve` lists `list_bots`, `ask_bot` and `get_reply`, and lists
  none with `KIROCREW_SPAWNED=1` (`test_mcp_serve.py`).
- `ask_bot` returns a Bot's reply, and a second `ask_bot` with the conversation
  id continues the conversation.
- A turn past the wait is answered "still working" with its `response_id` and
  its pending approvals, and `get_reply` then returns the reply.
- A turn whose stream is silent for as long as a turn may run still brings its
  reply.
- A real Kiro CLI starts the server from its MCP config, lists the Bots and asks
  one, against an isolated gateway.

## 8. Backward compatibility

Compatible. The change adds a CLI action and its tools. `kirocrew mcp reload`
and every route behave as before. It stores no data and adds no config key, so a
`git revert` removes all of it.

## 9. Security considerations

- The bearer is the owner's, so a client has the owner's reach over the Crew API,
  as a script with `kirocrew token --bearer` has. Section 4 leaves a narrower
  grant out of scope.
- The secret and the bearer are written only after the peer on that connection
  is proven to be this install's gateway.
- The server opens no port. It reaches the gateway on loopback or the owner-only
  unix socket.
- Prompt injection: a client's model can be steered to ask a Bot something. The
  Bot's tool calls still pass the same approval gate as any chat, the person
  answers it in the dashboard, and no tool here can answer an approval.

## 10. Alternatives considered

- **A delegated grant per client**, which the feature scan proposed first: an app
  credential from local authorization, scoped to some Bots. Not chosen now:
  `POST /v1/responses` serves the owner only (`OWNER_ONLY_PUBLIC_ROUTES` in
  `crew_api_auth.py`), and `models_for_grant` lists nothing for an app. Letting
  an app credential run a turn is a new caller class, a change of its own.
- **A remote MCP endpoint on the gateway.** It needs a new route and its own
  authentication, and it reaches past this computer. Out of scope.
- **An app in its own repository.** The server needs the peer proof and the
  owner's local sign-in in `cli_server_peer`, which live in core. It has no
  manifest, page or app backend, so the no-built-in-apps rule does not apply: it
  is a CLI action, like `kirocrew token`.
- **One `ask_bot` that waits for the whole turn.** A turn longer than the
  client's tool-call limit would fail, and with it the person's wait.

## 11. Open questions

- Should a later change let a delegated grant run a turn, so that a client can
  hold less than the owner's reach?
