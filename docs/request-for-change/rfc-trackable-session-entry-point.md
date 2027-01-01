---
title: Trackable Session Entry Point — launch a dashboard chat session from an external caller
summary: "Nothing. Proposal for #7697: an authenticated `POST /api/hooks/session` that opens a real dashboard chat session and returns its id and link. Verified against `origin/main` on 2026-12-14: `/api/hooks/agent` runs a `hook:*` ephemeral session, and the `session_create` MCP tool needs a Kiro Crew caller identity."
status: draft
author: mvn-bachhuynh-dn
created: 2026-12-13
last-audited: 2026-12-14
audited-at: 9703547efb
doc-pr:
implementation-prs: []
tracking-issues: [7697]
supersedes: []
superseded-by: []
---
# RFC: Trackable Session Entry Point — launch a dashboard chat session from an external caller

- Status: **draft.** Nothing here is implemented. Every "today" claim was read from `origin/main` on 2026-12-13 and cites a symbol or doc, not a line number.
- Author: mvn-bachhuynh-dn
- Created: 2026-12-13
- Related: [#7697](https://github.com/kirodotdev/KiroCrew/issues/7697) (the request), `rfc-webhook-subscriptions.md` (wakes an *existing* session; does not create one), `rfc-session-address-model.md` (session identity), `src/kiro_crew/docs/inbound-webhooks.md`, `src/kiro_crew/docs/session-control.md`.

## 1. Problem

An external caller (a script, CI job, another agent, a kiro-cli agent) that sends a prompt to Kiro Crew over HTTP gets **no session it can open in the dashboard**.

- `POST /api/hooks/agent` (`dashboard/handlers/hooks.py`, `api_hooks_agent`) runs one unattended turn in a `hook:*` session. When the turn ends the session is released and reset ("Session lifecycle" in `inbound-webhooks.md`). The caller gets a result by dashboard notification and an owner Slack DM, and a run record on the Webhooks page. There is no conversation to open, continue or fork.
- The `kirocrew-dashboard` MCP tools `session_create` / `session_send` do create and drive a sidebar session, but they authorize on the *calling Kiro Crew session's* gateway-issued identity and need that caller to be an open dashboard session. An MCP server in another client's config has no identity channel, so they are unsupported from outside (`docs/architecture/mcp.md`).
- `kirocrew spawn run --async` makes a background subagent: no chat, and subagent transcripts are excluded from the sidebar's older-sessions list. `kirocrew cron add --at` makes a `cron-<id>` chat tab but returns a job id, not a session id. `kirocrew chat -m` runs its own backend in the CLI process and leaves nothing in the dashboard.

Consequences for a person who drives Kiro Crew by API:

1. They cannot watch a long run live; they see only the final notification.
2. They cannot take over: answer a question, approve a tool, steer, or continue the thread. A tool request that the hook gate does not auto-approve is **denied**, because nobody can answer it.
3. Context across calls is hand-carried through `register_hook`, because every call starts from nothing.

## 2. Goals and non-goals

Goals

- G1. One authenticated call opens a **real dashboard chat session**, runs the first prompt, and returns an id and a dashboard link.
- G2. The caller can send follow-up prompts to that id.
- G3. A human can open the session in the dashboard, watch it, approve tools, steer and continue it, exactly as for a session they started themselves.
- G4. The external caller is no more privileged than today's webhook caller, plus the ability to *create* sessions of its own.

Non-goals

- N1. Not a general remote-control API for the dashboard (navigate, focus, approvals list). That is #38377.
- N2. No change to `hook:*` ephemeral behaviour. Existing webhook callers are unaffected.
- N3. No new transport. Bearer/HMAC webhook auth is reused.
- N4. Not a way to reach a session the caller did not create (that is `rfc-webhook-subscriptions.md`).

## 3. Options

### A. A `track` flag on `POST /api/hooks/agent`

Add `track: true` to the existing payload. The route then creates a dashboard slot instead of a `hook:*` one.

- (+) Smallest surface; callers already have the route and token.
- (−) Overloads one route with two lifecycles (ephemeral and durable), two permission models (auto-approve-or-deny vs. human approval) and two response shapes. The `hook:` prefix is a deliberate isolation boundary ("keeps a webhook caller out of your dashboard sessions"); a flag that quietly removes it is easy to misuse.

### B. A sibling route family `POST /api/hooks/session` (recommended)

A new route, same auth and token store, explicit lifecycle:

- `POST /api/hooks/session` — create a slot and run the first turn.
- `POST /api/hooks/session/{id}/message` — next turn in a session this token created.
- `GET /api/hooks/session/{id}` — state, last result, link.

- (+) Keeps `hook:*` semantics untouched (N2). Lifecycle, response and scope are explicit in the URL. Follow-ups and status are natural.
- (−) New code path; must reuse, not copy, the slot-creation core behind `POST /api/chat/slots`.

### C. Let external callers use the `session_create` / `session_send` MCP tools

Give an out-of-process MCP client an authenticated way in.

- (+) Reuses the tool contract.
- (−) The identity model is "the caller is an open Kiro Crew session"; an external caller is the opposite. Needs a second identity class inside every session-control check. Largest security blast radius.

**Recommendation: B**, implemented as a thin handler over the existing slot-create and send cores.

## 4. Proposed design (Option B)

### 4.1 Request

```
POST /api/hooks/session
Authorization: Bearer <webhook token>   (same HMAC rules as /api/hooks/agent)

{ "message": "...",              // required, first prompt
  "name": "optional title",
  "agent": "kirocrew",           // must be allowed for the token
  "project": "/abs/workspace",   // optional; must be allowed for the token
  "wait": false }                // true = block until the turn ends, up to timeoutSeconds
```

### 4.2 Response

```
202 { "sessionId": "...", "slot": "...", "url": "<dashboard>/chat/<slot>", "state": "running" }
```

`wait: true` returns `200` with `result` and `state: "idle"` instead, bounded by the same 600 s ceiling as `/api/hooks/agent`.

### 4.3 Identity and ownership

- The slot is a normal dashboard chat slot owned by the **gateway owner**, labelled with the token name (provenance shown in the sidebar, e.g. "via webhook: <token name>").
- The token records which session ids it created. `message` and `GET` accept only those ids (N4). A token cannot address another dashboard session.
- The key is opaque and server-minted. The caller never supplies a `sessionKey`, so the `hook:` namespace rule is not weakened.

### 4.4 Tool approvals

The reason `/api/hooks/agent` denies unapproved tools is that nobody is present. A tracked session has a human surface, so a tool request that needs approval **waits in the dashboard approvals UI** like any chat. The caller sees `state: "waiting_approval"` on `GET`. A per-token `autoApprove` ceiling reuses the hook gate for callers that want unattended behaviour; it cannot exceed `POLICY ∩ PROFILE`.

### 4.5 Authorization and abuse limits

- New token scope `session:create`, off by default. Existing tokens keep working and gain nothing.
- Per-token allowlists for `agent` and `project`.
- Reuse `dashboard/create_rate_limit.py` (`SESSION_CREATE`) and the webhook failed-auth throttle (10 / 60 s → 429 for 300 s).
- Per-token cap on concurrently open tracked sessions, plus an idle expiry so a loop does not fill the sidebar. Expired sessions are archived, not deleted.
- Owner-only management routes stay owner-only.

### 4.6 Observability

Each create / message appends a SEL event (`webhook.session.create`, `webhook.session.message`) carrying token name, agent and session id, and shows in the Webhooks run list with a link to the session.

### 4.7 CLI parity

Per `AGENTS.md`, an LLM-facing capability ships as a CLI command and an MCP tool too: `kirocrew session new "<prompt>" [--wait]` and `... send <id> "<prompt>"`, authenticating with the gateway IPC secret as `spawn run` does, and an MCP tool that is stateless and takes the caller identity from the gateway as `spawn_run` does.

## 5. Open questions (maintainer decisions)

1. Route family (B) vs. flag (A) vs. external MCP identity (C).
2. Owner of the slot: always the gateway owner, or the token's own principal when shared-crew attribution is on (`shared-crew.md`)?
3. Should `wait: true` exist at all, or only polling (`GET`) and a completion notification?
4. Idle expiry default, and whether tracked sessions are exempt from `session.timeout_secs`.
5. Does the CLI/MCP variant belong in this RFC or a follow-up, given #38377 (local control API) overlaps it?

## 6. Phases

1. `POST /api/hooks/session` + `GET`, scope, rate limits, SEL, docs, tests.
2. `.../message` follow-ups.
3. CLI and MCP parity.

Each phase is independently shippable; phase 1 alone satisfies G1 and G3.

## 7. Risks

- A token with `session:create` can spend the owner's model credits and run tools in the owner's workspaces. Mitigated by the default-off scope, allowlists, concurrency cap and approval-in-dashboard default; the residual risk equals today's webhook caller with auto-approve enabled.
- Sidebar noise from automated callers. Mitigated by the provenance label, the cap and idle archival.
- Divergence from the slot-create core. Mitigated by requiring the handler to call the same function as `POST /api/chat/slots`; a test pins that no second creation path exists.

## 8. Testing

- Unit: scope off → 403; allowlist miss → 403; foreign session id → 404; rate limit → 429.
- Integration: create → message → GET reaches `idle`; the slot appears in the dashboard session list with the provenance label; a gated tool waits instead of being denied.
- Regression: `/api/hooks/agent` behaviour byte-identical (ephemeral, `hook:` prefix, deny-on-gate).
