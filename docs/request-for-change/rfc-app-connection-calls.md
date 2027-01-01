---
title: "Connection calls for apps: the gateway calls approved Connection tools with the Crew-held sign-in"
summary: "Accepted 2026-12-07 by maintainer buluoray, who approved and merged [#47197](https://github.com/kirodotdev/KiroCrew/pull/47197) and decided open question 1 there (standing approval, write tools included). Maintainer bolichen97 signed off that design and the security-path change on 2026-12-15 ([#53226 comment](https://github.com/kirodotdev/KiroCrew/pull/53226#issuecomment-7752265657)). Phase 1 is on main: `permissions.connectionCalls` (`apps/connection_call_grants.py`, an explicit-only family in `manager_records._OWNER_APPROVED_FAMILIES`), `POST /api/apps/{name}/connections/{slug}/call` and `ctx.connection_call` (`apps/connection_calls.call_connection_tool`), seam level 127. Each approval is bound to the grant id of the sign-in it was given under (`crew_oauth.Tokens.grant`, `connection_call_grants.connection_consent_bindings`), so a new sign-in or a Disconnect asks the owner again. Not built: unticking one tool on the app's page, Phase 2 (the status call and SDK helpers) and Phase 3 (the App Kit example). Verified at `061182cc6c`."
status: partial
author: schleidl
created: 2026-11-25
last-audited: 2026-12-07
audited-at: 061182cc6c
doc-pr: 47197
implementation-prs: [53226]
tracking-issues: [26266]
supersedes: []
superseded-by: []
---

# RFC: Let Apps Use a Person's Connections

> **Status:** `partial`. Accepted 2026-12-07 by maintainer buluoray, who approved and
> merged #47197 and decided open question 1 on it (standing approval, no "ask each time").
> Maintainer bolichen97 signed off that design, write tools included, and the security-path
> change on 2026-12-15 ([#53226 comment](https://github.com/kirodotdev/KiroCrew/pull/53226#issuecomment-7752265657)).
> Phase 1 is on main: `permissions.connectionCalls`, the owner-approved `connectionCalls`
> family, `POST /api/apps/{name}/connections/{slug}/call` and `ctx.connection_call`
> (`apps/connection_calls.py`, App Kit seam level 127). Built narrower than appendix C: only
> the app's own token may call the route (the dashboard owner's session is refused), and an
> approval is for one sign-in: it is given only while the Connection is connected, it names
> that grant's id, and a call sends a token only under the approval of its grant, so a
> Disconnect or a new sign-in asks the owner again. Not built yet: a control on the app's page that
> unticks one tool (the app's approvals end today by uninstalling it or a Disconnect;
> turning it off stops its calls until it is turned on again under the same sign-in),
> and Phases 2 and 3.
> It answers [#26266](https://github.com/kirodotdev/KiroCrew/issues/26266).
> It is the follow-up that section 9 of the accepted
> [rfc-app-kiro-bff-calls.md](rfc-app-kiro-bff-calls.md) left to "its own RFC", and
> it builds on [rfc-crew-owned-oauth.md](rfc-crew-owned-oauth.md). The main text
> describes the idea. The [appendix](#appendix-technical-detail) holds the exact
> shapes, limits and error codes for whoever builds it.

## In one paragraph

When a person connects Atlassian (or another service) in Settings › Connections,
only chat can use that sign-in today. An app cannot. A Jira app has to ask for a
second API token, or run a whole agent turn and read the model's prose. This RFC
gives apps a direct path. The app lists the Connection tools it needs, for example
"read a Jira issue". The owner approves that list. When the app asks, Kiro Crew
calls the tool with the sign-in it already holds and sends back only the result.
The app never sees the token.

## Background

- **Connection.** An external account linked in Settings › Connections. Behind
  each Connection is the vendor's MCP server, which offers named tools such as
  `getJiraIssue` or `searchJiraIssuesUsingJql`.
- **Crew-held sign-in.** With the `crew_oauth` Feature Preview on, the Kiro Crew
  gateway runs the OAuth sign-in itself and keeps the token in its vault. Chat
  sessions on every harness already use it through the gateway.
- **App.** An installed extension with a backend, a page in the dashboard, and
  optional hooks that run inside the gateway. An app declares what it may do in
  its manifest, and the owner approves it.
- **Kiro calls.** The accepted [rfc-app-kiro-bff-calls.md](rfc-app-kiro-bff-calls.md)
  already lets an app call approved Kiro operations through the gateway without
  holding the Kiro token. This RFC applies the same pattern to Connections.

## The problem

1. **Apps cannot use a Connection.** The token sits in the gateway, and the only
   code that may spend it is chat's proxy, gated on a per-session approval.
2. **People sign in twice, or not at all.** The Jira Issues panel needs its own
   API token. Some Atlassian organizations forbid personal API tokens (#26266), so
   the panel fails for them, even though their Atlassian Connection could read the
   same issues.
3. **The workaround is poor.** An app can start an agent turn and ask the model to
   fetch the data. That is slow, costs tokens and returns prose instead of data.
4. **The owner has no say.** Nothing shows, or lets the owner approve, which
   Connection tools an app would use.

## The proposal

### How it works

```
1. App author   declares in the manifest: "atlassian: getJiraIssue, searchJiraIssuesUsingJql"
2. Owner        sees the list on install and approves some or all of the tools on the app's page
3. App          asks Crew: "call atlassian / getJiraIssue with these arguments"
4. Crew         checks the approval, adds the sign-in, calls the vendor's MCP server
5. App          receives the tool's result as JSON, and nothing else
```

The app can ask from three places, the same three that Kiro calls allow: its
backend, its dashboard page, and its in-gateway hooks. A chat tool that an app
offers (its `agentTools`) reaches a Connection the same way: the chat calls the
app's tool, and the app's handler makes the Connection call.

### What stays true

- **The token never leaves the gateway.** The app gets results, never the access
  token, the refresh token or the client secret.
- **Nothing is approved by default.** Installing an app approves no Connection
  tool. The owner ticks the ones they want and can approve the rest later in the
  same place; none starts ticked. An update that adds a tool waits for a new
  approval. Turning the app off, uninstalling it or a Disconnect stops the next
  call (a control that unticks one tool is not built yet).
- **Approval is by exact tool name.** No wildcards and no prefixes. Names compare
  case-sensitively.
- **Crew picks where the call goes.** The call always goes to the Connection's
  known MCP server address. The app never chooses a host, a path or a header.
- **The existing safety rules still apply.** The governance ceiling can still
  forbid a tool, and Crew checks the arguments against the tool's own schema before
  sending anything.
- **Every call is recorded.** One log line and one audit row per call, without the
  token, the arguments or the result.

### What it does not do

- It does not change how chat uses Connections. That remains
  `rfc-crew-owned-oauth.md`'s job.
- It does not let an app start a sign-in. Only a person pressing Connect does that.
- It does not let an app call a vendor's REST API with the token. Only MCP tools.
- It does not cover Connections Crew does not hold the sign-in for (kiro-cli-held
  grants, owner-added custom servers). Those answer "unavailable".
- It does not migrate the Jira Issues panel. That is a later step (see Rollout).

## Key decisions

| Decision | Why |
|---|---|
| Crew makes the call; the app never gets the token | A readable token can leave the machine and be replayed against any tool or API. Kiro calls chose the same for the same reason. |
| Approvals name MCP tools, not REST URLs | Crew's sign-in issues the token for the vendor's MCP server only (RFC 8707 `resource`). Atlassian's MCP scopes do not cover its REST API (#26266). |
| Only the host owner approves | Crew holds one sign-in per provider today, so every call spends the owner's account. Teammates in a Shared Crew cannot approve. Per-person sign-ins come later. |
| No per-call prompt | Same as Kiro calls: the owner's standing approval of a named tool is the consent, write tools included (open question 1, decided). |
| No new Feature Preview | The feature only works where `crew_oauth` already holds the sign-in; elsewhere every call answers "unavailable". |

## Risks

- **Write tools act without asking.** An approved `createJiraIssue` changes the
  person's data at the vendor with no prompt. The owner approves it by name, and
  that is enough (open question 1, decided). Turning the app off, uninstalling it
  or a Disconnect stops the next call; unticking one tool is not built yet.
- **The app's own credential.** Whoever holds the app's token can call that app's
  approved tools, the same exposure Kiro calls have.
- **Vendor content is untrusted.** A result is data from outside. An app that feeds
  it to an agent should mark it untrusted. Crew never puts a result into a chat
  transcript on its own.
- **Load.** Limits on calls in flight and on request and reply size stop one app
  from flooding the person's vendor account or the gateway.

## Rollout

| Phase | What ships | Done when |
|---|---|---|
| 1 | The manifest key, the owner approval, the call from backend, page and hooks, the checks, logs and audit | Tests against a fake MCP server prove approved calls work, unapproved ones never reach the vendor, and the token appears in no log, error or audit row. |
| 2 | A status call so the app can show "connected" or "sign in required", and SDK helpers to read it and open Settings › Connections | The status names only the Connections the app declared and no account details. The SDK starts no sign-in. |
| 3 | App Kit docs: an example chat tool that makes a Connection call | The example shows every approval the call needs. |

Later, outside this RFC: the Jira Issues panel can read through the Atlassian
Connection instead of an API token (or move into an app), and calls can spend the
requesting person's own sign-in once
[rfc-crew-oauth-per-person-connections.md](rfc-crew-oauth-per-person-connections.md)
ships.

## Alternatives considered

- **Give the app the token.** Rejected: the token could leave the machine.
- **REST calls with the token** (section 9's first sketch). Rejected for now: the
  token is issued for the MCP server, not the REST API. It can be a second kind of
  entry later.
- **Ask a running KAS session to call the tool** (#26266's proposal). Rejected: works
  on one harness only, needs a live session, and changes another team's engine.
  The gateway already holds the token itself.
- **Mount the Connection on the app's agents.** Rejected: a second agent path beside
  the accepted `agentTools` one, and it widens the rule that keeps user-installed
  apps from copying the owner's MCP servers.
- **Run an agent turn and ask the model.** Works today, but slow, costs tokens and
  returns prose.

## Open questions

1. **Write tools.** Decided 2026-12-07 by maintainer buluoray on #47197: standing approval
   is enough. The owner approves a tool once when granting it to the app, and the app can
   call it from then on. There is no "ask each time" mode. Turning the app off,
   uninstalling it or a Disconnect stops the next call; unticking one tool is not
   built yet.
2. **Shared Crews, after per-person sign-ins.** A backend or hook call names no
   person. Refuse it, or extend the per-person consent rules to app backends?
3. **Connection reuse.** Open a fresh MCP session per call (phase 1), or keep one
   warm per sign-in?
4. **Account disclosure.** May the status call name the connected account?
5. **Limits.** Are 8 Connections per app, 32 tools per Connection, 8 calls in flight
   and 60 seconds per call right?

## Unverified items

- No call to a real vendor has been recorded yet, so the latency and session needs
  of a gateway-made `initialize` + `tools/call` with a Crew-held token are unknown.
- Atlassian's exact tool names and their case (#42524).
- #26266's claims that `getJiraIssue` covers every field the Jira panel shows and
  that Atlassian's MCP scopes exclude its REST API.

---

## Appendix: technical detail

Paths are under `src/kiro_crew/` unless they start with `docs/`. Verified at
`87a55854da`.

### Where things stand on main

- `crew_oauth.access_grant` (`connections/crew_oauth.py`) has one caller,
  `crew_oauth_proxy.handle`, which forwards a `tools/call` only against a
  single-use, session-bound approval (`note_approval`, `gate_calls`).
- Chat on every bridged harness uses that proxy
  (`ACP_BACKENDS_CREW_OAUTH_BRIDGE` in `agent_sdk/backends_mcp.py`; #33597, #33799).
- `Permissions` in `apps/manifest_sections.py` has no Connection key;
  `apps/point_grants.py` registers no `connectionCalls` family; the App SDK
  exports nothing about Connections.
- `_apply_agent_mcp_policy` (`apps/bridges_agents.py`) lets only a built-in app copy
  a server the default agent mounts.
- The Jira Issues panel authenticates with its own API token
  (`dashboard/source_providers/jira.py`).

### A. Manifest

```json
"permissions": {
  "connectionCalls": {
    "atlassian": ["getJiraIssue", "searchJiraIssuesUsingJql"]
  }
}
```

- Keys: registry slugs in `crew_oauth.SUPPORTED_SLUGS`; anything else is a
  validation error. At most 8 keys.
- Values: exact MCP tool names, at most 32 per key, each 1 to 128 characters from
  `A-Z a-z 0-9 _ - .` (the set the
  [2025-11-25 MCP spec](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
  recommends). Case-sensitive; deduplicated in manifest order; never rewritten.

### B. Grant family

- `connectionCalls`, registered with `register_permission_grants`,
  `explicit_only=True`, added to `_OWNER_APPROVED_FAMILIES`
  (`apps/manager_records.py`). One entry is `<slug>/<tool>`; a tool name cannot hold
  `/`.
- Install approves none; an update holds new entries back; a teammate's approval
  gets 403 `owner_only` (as `routes_kiro.kiro_consent_refusal`).
- Reader: `app_connection_calls(app_name) -> frozenset[str]`, modelled on
  `kiro_operations.app_kiro_operations`: read fresh per call, empty unless the app is
  enabled, `execution.third_party_ceiling_closed` admits it, and the live manifest
  still declares the entry.

### C. Calling surfaces

```
POST /api/apps/{name}/connections/{slug}/call
{ "tool": "getJiraIssue", "arguments": { "cloudId": "…", "issueIdOrKey": "PROJ-1" } }
```

```python
result = await ctx.connection_call("atlassian", "getJiraIssue", {"issueIdOrKey": "PROJ-1"})
```

- The route sits in the app's own namespace (`app_token_path_allowed` in
  `dashboard/token_auth_app_scope.py`), so no `permissions.api` prefix is needed.
- Callers are admitted as `routes_kiro.kiro_caller` admits them: app `{name}`'s own
  app token, or the dashboard owner. Anything else gets 403 `forbidden`.
- Success is 200 with the MCP `CallToolResult` (`content`, `structuredContent`,
  `isError`). A tool's own `isError: true` is still a 200.
- `ctx.connection_call` raises `ConnectionCallError` carrying the route's `code`,
  `message` and `status`.
- Both run one core function in a new module, `apps/connection_calls.py`, in this
  order; a refusal at any step sends nothing to the vendor:
  1. resolve the app;
  2. exact membership of `f"{slug}/{tool}"` in `app_connection_calls(app)`;
  3. check the body (section E);
  4. `crew_oauth.custody_on(slug)` and `crew_oauth.holds_grant(slug)`;
  5. the governance ceiling's `mcp` scope admits `@<slug>/<tool>`, evaluated as
     `mcp_gateway/app_call.py` `_governance_denial` does;
  6. open the MCP session, validate arguments, call, answer (section D).

### D. Sign-in, endpoint and MCP session

- Token from `crew_oauth.access_grant(slug)`. On a vendor 401, renew the refused
  revision once (`refused=`) and retry once, as the proxy does. No other retry: tool idempotency
  is unknown.
- Endpoint: the slug's registry `mcp_url`, HTTPS only, redirects never followed, not
  configurable. The DCR sign-in binds the token to it (RFC 8707 `resource` in
  `crew_oauth_dcr.py`).
- Session: `initialize`, `notifications/initialized`, `tools/list` (cached per slug
  for 5 minutes), `tools/call`, relaying `Mcp-Session-Id` and
  `MCP-Protocol-Version`. Phase 1 opens one session per call.
- Arguments validated against the tool's `inputSchema` with
  `validation.validate_mcp_tool_arguments`. Tool annotations (`readOnlyHint`, …) are
  vendor-supplied and never an authorization input.
- 60 seconds per call, end to end.

### E. Limits

- Request: a JSON object with `tool` and `arguments`, at most 1 MiB and 32 levels
  deep.
- Reply: at most 8 MiB (checked on `Content-Length` and bytes read). A
  `text/event-stream` reply is read up to the JSON-RPC response with the call's `id`.
  The server's own requests on it are answered (`ping`) or declined, and are never
  taken for the response, whatever their `id`.
- At most 8 calls of one app in flight; the ninth gets 429 with `Retry-After: 1`.

### F. Status (phase 2)

- `GET /api/apps/{name}/connections`, same callers, answers for declared slugs only:
  `{slug, name, state, approved, heldBack}` with `state` in `connected`,
  `sign_in_required`, `unavailable`. No account, expiry or other provider.
- SDK: `useConnections()` and `openConnectionSettings()` (opens
  `/settings/connections`) in `@kirocrew/app-sdk`; hooks read
  `ctx.connection_status(slug)`. Ships as App Kit seam level +1, with the vendor-stub
  export.

### G. Chat tools

A third-party app's chat tool needs four approvals, all failing closed: the owner's
`agentTools` grant, the agent mounting `kirocrew-apps`, the person's per-call prompt
(all from [rfc-app-agent-tools-third-party-grant.md](rfc-app-agent-tools-third-party-grant.md)),
and the `connectionCalls` grant. A first-party app's own agent follows
[rfc-app-own-agent-tools-grant.md](rfc-app-own-agent-tools-grant.md). No Connection is
mounted on an app's agents, and their stdio `mcpServers` get no credential.

### H. Errors

Body `{"error": {"code", "message"}}`, plus `upstream` for a vendor error. No status
is 401, because an app client renews its app token on a 401.

| Case | Status | `code` |
|---|---|---|
| Caller is neither app `{name}`'s token nor the owner | 403 | `forbidden` |
| App not enabled | 403 | `app_disabled` |
| Entry not declared | 404 | `unknown_connection_call` |
| Declared, not approved | 403 | `connection_call_not_approved` |
| Body too large / too deep | 413 | `body_too_large` |
| Body not an object with `tool` and `arguments` | 400 | `invalid_json` |
| Crew does not hold this Connection's sign-in, or its OAuth app is not configured | 409 | `connection_unavailable` |
| No grant, or the vendor refused the refreshed token | 409 | `connection_sign_in_required` |
| Governance ceiling denies the tool | 403 | `connection_governance_denied` |
| Tool not in the server's `tools/list` | 404 | `connection_tool_missing` |
| Tool not on the 10 `tools/list` pages read, and the list goes on | 502 | `connection_tool_list_truncated` |
| Vendor answered HTTP 403 (the account lacks access) | 403 | `connection_permission_denied` |
| Arguments fail the tool's `inputSchema` | 400 | `connection_invalid_arguments` |
| The tool's `inputSchema` uses a rule the check cannot apply | 502 | `connection_tool_schema_unsupported` |
| Vendor answered a JSON-RPC error or an HTTP error other than 401 and 403; the tool may have run unless it is a 4xx | 502 | `connection_call_failed` |
| Timeout or network error before `tools/call` is sent, or a sign-in that could not be read or renewed right now | 504 / 502 | `connection_unreachable` |
| Timeout or network error after `tools/call` is sent: the tool may have run | 504 / 502 | `connection_bad_reply` |
| Reply too large, nested too deep, not JSON-RPC, holding a number JSON cannot carry, with no answer, or with a malformed `CallToolResult` | 502 | `connection_bad_reply` |
| More than 8 calls of one app in flight | 429 | `too_many_calls` |

`connection_sign_in_required` carries the hint "Connect it in Settings ›
Connections." `connection_call_failed` carries `upstream: {status, type, message}`,
the message cut to 300 characters and passed through `security/text_redaction.py`.

### I. Logs and audit

- Log line per call: app, slug, tool, vendor status, duration, byte counts.
- Audit row per call: caller kind, app, slug, tool, outcome and the approving entry,
  as `audit_kiro_call` writes for Kiro calls.
- A test plants a token from `kiro_crew.testing.synthetic_credentials` and asserts it
  is absent from every log record, error body and audit row.

### J. Docs to update in phase 1

`docs/system-specs/modules/app-kit-platform.md`, `docs/app-kit/api-reference.md`
and `docs/app-kit/manifest-reference.md`.
