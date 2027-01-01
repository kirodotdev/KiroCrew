---
title: Rebuild an MCP App frame after a reload, a reopened chat or an unattended turn
summary: "Shipped in [#58496](https://github.com/kirodotdev/KiroCrew/pull/58496) for [#47477](https://github.com/kirodotdev/KiroCrew/issues/47477): a `meta.mcp_app_ref` spool id on the lead row and an owner-only `POST /api/mcp-apps/rebuild` rebuild an MCP App frame after a reload, a reopened chat or an unattended turn, with the render-once gate, 24 h lifetime, caps, sandbox and CSP unchanged. [`../system-specs/modules/mcp-apps.md`](../system-specs/modules/mcp-apps.md) owns the shipped behaviour."
status: implemented
author: chenmingwei23
created: 2026-12-24
last-audited: 2027-01-01
audited-at: 19cb1d73af
doc-pr: 58473
implementation-prs: [58496]
tracking-issues: [47477]
supersedes: []
superseded-by: []
---

# RFC: Rebuild an MCP App frame after a reload, a reopened chat or an unattended turn

Status: implemented. A maintainer accepted the design
([comment](https://github.com/kirodotdev/KiroCrew/pull/58496#issuecomment-8176963625)),
and [#58496](https://github.com/kirodotdev/KiroCrew/pull/58496) shipped it. Audited
2027-01-01 at `19cb1d73af`: `api_mcp_apps_rebuild` in
`src/kiro_crew/dashboard/handlers/mcp_apps.py` and `rebuild_frame` in
`mcp_apps_render.py` are on main, and
[`../system-specs/modules/mcp-apps.md`](../system-specs/modules/mcp-apps.md) owns the
shipped behaviour, including the client's error and side-panel details, which this
document does not track. Answers
[#47477](https://github.com/kirodotdev/KiroCrew/issues/47477) (`tier:T3`) and the two
rulings [#11985](https://github.com/kirodotdev/KiroCrew/pull/11985) left open: whether the
render-at-most-once gate may be relaxed, and how the `callback_secret` reaches a rebuilt
frame.

## Summary

Store a reference to the spool record on the tool row that owns the app, and add one
owner-only route that returns the same render payload the live `mcp_app_render` event
carries, after checking that the row asking is the row the render claim names. The
dashboard calls it when a row that had an app has no live payload, and keeps that row out
of the "Worked through N steps" fold. The render-once gate, the spool format, the 8 MiB
cap, the 24 h record lifetime, the sandbox and the CSP stay as they are.

## Motivation

Measured at `5ca954bf7b`:

- `mcp_apps_render.handle_tool_result` sends the payload once, through
  `broadcast_ws_owners`. With no owner socket attached the send reaches nobody, and the
  claim is spent anyway (by design, see `ToolResultRender`).
- `website/src/store/chat/mcpApps.ts` holds payloads in memory only. A reload empties it.
- `ToolCallLine` then shows the absence notice ("An app from this step is not viewable
  here"), and `TurnBlock`'s `isMcpAppItem` keeps a row out of the fold only when a live
  payload exists, so the row folds away.

The result: an app produced by an unattended turn (a cron, a `session_send`, a conductor
dispatch) is never seen by anyone, and an app seen live is gone after a reload. Both cases
were reproduced on a real chat: the tool returned the app twice, the rows carried
`meta.mcp_app` and `meta.mcp_app_lead`, and the chat showed only "Worked through 9 steps".

The data a rebuild needs is already on disk for 24 h: the spool record (HTML, CSP,
permissions, tool input, result, `callback_secret`) and its claim sidecar
(`<id>.rendered`, holding `slot_key` and the owning rows' `meta.mid`). What is missing is
a row-to-record link and a route that returns a past render.

## Goals

- A row whose app rendered (or was claimed with no viewer) shows the frame again at its
  tool call after a reload, after the chat is reopened, and on first view after an
  unattended turn, while the record lives.
- When the record is gone, the row shows the existing notice, at the tool call.
- No new way for a marker, a guest socket, an app token or another session to obtain a
  render or a `callback_secret`.

## Non-goals

- Frame-internal state (that is #43003 /
  [rfc-mcp-app-model-context-and-frame-storage.md](rfc-mcp-app-model-context-and-frame-storage.md)).
- Lengthening the 24 h record lifetime, or re-reading the `ui://` resource from the
  producing server. Listed under Decisions as options, not proposed.
- Any change to the gateway, the spool writer, the sweep, or the side-panel host.

## Design

### 1. The persisted reference

The lead row (the one `meta.mcp_app_lead` marks) gains

```json
"mcp_app_ref": {"spool_id": "<32 lowercase hex>"}
```

written in the same `dict.update` that writes `mcp_app` and `mcp_app_lead`, at both
writers (`_on_tool_result` and `_render_subagent_app`), and carried in the
`chat_message_update` patch that already announces the flag. It is set only when
`handle_tool_result` reports the claim as taken or spent by this row, so a marker echoed
into another call (`"inert"`) never produces a reference.

The reference is an index, not a grant. The spool id is the marker the model already read;
`api_mcp_apps_call` already documents that it "authorizes nothing" without the
`callback_secret`. No HTML, CSP, secret or tool data is written to the transcript.
Server and tool are already on the row (`meta.mcp_server`, `meta.tool_name`), and the
call id is `meta.tool_call_id`. No hash or size is stored: the record is written once
under a random id and never rewritten, and the route re-reads it with the existing caps.

### 2. The route

`POST /api/mcp-apps/rebuild`, body `{"spool_id": str, "mid": str}`, header
`X-Session-Key` (the same spelling `/api/mcp-apps/call` uses).

1. `_gate_app_capability_request`, unchanged: operator flag, authenticated owner,
   restricted-session block, record exists and is inside its TTL (`load_spool`), record
   session equals the caller's canonical session.
2. The claim sidecar must exist, parse within `_MAX_CLAIM_BYTES`, name the caller's
   canonical session as `slot_key`, and list `mid` in `row_ids`. A legacy empty sidecar,
   a claim written without a key, or a timestamp-only claim answers 404.
3. The reply is the payload `handle_tool_result` sends, built by the same function
   (credential and exfiltration-URL redaction included). The client adds its own slot key
   and the row's `tool_call_id`, which only key its own store.

A record with no session binding is not rebuilt: there is no session to hold the claim
against. A relayed remote pane may not call the route (it is on the pane's
credential deny list): `/call` lets a pane use a secret it was sent live, while
`/rebuild` would hand it one again, valid for the record's 24 h and so past the
pane's own capability. A relayed pane keeps today's notice after a reload.

Denials are SEL-audited like the other two app routes, with one exception: a missing
or expired record answers an unaudited 404, since rebuilding an old chat's row is
routine browsing, while a row the claim does not name answers an audited 404. 404
`unknown_app` covers every
"no longer available" case, so the client needs one fallback.

### 3. The client

- `TurnBlock.isMcpAppItem` also keeps a row out of the fold when it carries
  `mcp_app_lead` and `mcp_app_ref`.
- `ToolCallLine`, for such a row with no payload in `chat.mcpApps`, calls the route once
  per mount and dispatches the reply through the existing `sseMcpAppRender` reducer, so
  the 24-per-slot cap and slot eviction apply unchanged. On any failure it shows the
  existing notice.
- `McpAppFrame` mounts the rebuilt payload exactly as a live one: same sandbox doc, same
  CSP, same `ui/initialize` with the stored tool input and result.

## Decisions requested

**D1. The render-once gate.** Recommendation: keep it exactly as it is. The rebuild is
keyed on the row identity the claim recorded (`meta.mid`), never on a marker, so a marker
replayed into another turn or session still renders nothing, and a rebuild never takes or
releases a claim.

**D2. Re-delivering `callback_secret`.** Options: (a) return it in the owner-authenticated
HTTP reply of the route; (b) have the route trigger an owner-socket push instead; (c) never
re-deliver it, so a rebuilt frame cannot call tools. Recommendation: (a). The audience is
the same as `broadcast_ws_owners` (the owner's dashboard), the route refuses app tokens,
guests and restricted sessions before reading the record, and unlike the live path it has
no `broadcast_ws` fallback and is refused to a relayed remote pane. (b) adds a second
channel for the same audience; (c) leaves interactive apps broken after a reload.

Test plan for D2: one parametrized test,
`test/test_mcp_app_rebuild.py::TestTheRebuildRoute::test_a_refused_caller_gets_no_secret`,
sends a rebuild request for a claimed, live record as each of the four callers: an app
token, a guest, a restricted session, and a relayed remote pane (through the pane relay's
route classification). Each must get a refusal status, and the response body must not
contain the record's `callback_secret`.

**D3. Lifetime.** Options: (a) keep the 24 h TTL, so a rebuild after it answers 404 and the
row shows the notice; (b) keep claimed records longer, which also lengthens the callback
capability; (c) re-read the `ui://` resource from the producing server, which the record
cannot do today (it stores no resource URI) and which needs that server alive.
Recommendation: (a). It covers a reload and an unattended turn read the same day and
moves no capability lifetime.

**D4. Load cost.** A record can be up to 8 MiB. Options: (a) fetch on mount of the lead
row; (b) fetch when the row scrolls into view. Recommendation: (a) for the first PR, with a
`shortcut:` note: a transcript window rarely holds more than a few app rows, and the
store cap bounds what stays in memory. (b) follows when one opening of a chat, measured
from the browser's network log, sends more than 8 rebuild requests or receives more than
16 MiB of rebuilt payload in total. The `shortcut:` note in the code names that threshold.

## Backward compatibility

`Compatible`. `mcp_app_ref` is additive. A row written before it has none and keeps
today's notice. A build without the client half ignores the field; a build without the
route answers 404 and the client shows the notice. A `git revert` leaves an ignored field
on rows written meanwhile. No migration.

## Security considerations

- No new data on disk beyond a spool id the transcript's own tool text already carried
  before redaction stripped it.
- The route runs the same owner and session gate ladder as `/api/mcp-apps/call`; the
  endpoint checks then differ. `/call` asks the caller to present the record's
  `callback_secret`. `/rebuild` asks instead that the record's claim names the asking
  row, and then returns that secret to the owner's dashboard, the same audience the live
  event reaches.
- The rebuilt frame gets the sandbox, CSP and permissions the record declares, which are
  the ones the live frame got.

## Alternatives considered

- **Payload in the transcript.** Multi-MB rows in history and the `callback_secret` on
  disk in the session file. Rejected (also the #2748 triage).
- **Browser storage.** Lost on another device, after eviction, and for an unattended turn
  that no browser saw. Rejected.
- **Find the record by scanning sidecars for the row's `mid`, with no row field.** No new
  field at all, but every rebuild scans the spool (bounded, as
  `load_claimed_row_groups` is) and the client cannot tell which rows to keep out of the
  fold before asking. Kept as the fallback if D1-D2 are accepted but a new row field is
  not.
- **Relax the render-once gate.** Re-opens the marker replay #11985 closed. Rejected.

## Migration plan

One phase, one PR: the row field, the route, the client fetch and fold rule, and the
spec text in `docs/system-specs/modules/mcp-apps.md` and `src/kiro_crew/docs/mcp-apps.md`.
Exit criteria: a test proves a reloaded transcript draws the frame at the tool call and
the row is not inside the fold; a test proves the route refuses a `mid` the claim does not
name, another session, a guest, and an expired record; a real-machine check shows a chat
reopened after an unattended turn drawing the frame.
