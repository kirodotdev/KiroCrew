---
title: Move a portable cron schedule between connected crews
status: draft
author: malharmn
created: 2026-12-14
last-audited: 2026-12-14
audited-at: bcccb21a57ea
doc-pr: null
implementation-prs: []
tracking-issues: [7577]
supersedes: []
superseded-by: []
---

# RFC: Move a portable cron schedule between connected crews

Status: draft. Maintainer decision requested for [#7577](https://github.com/kirodotdev/KiroCrew/issues/7577).

## Summary

Let an owner move one prompt-only cron schedule from a source crew onto an already connected destination. Preserve the schedule, time zone and paused state. At most one crew can claim a scheduled or manual run of the transferred job at a time. During an interruption, both crews may be unable to run it until the handoff resumes.

## Motivation and scope

An owner moving a recurring report from a laptop to an always-on crew currently has to recreate the schedule and disable its original. If both schedules remain active, each can send the same report or perform the same write. A transfer should make the ownership change explicit and recoverable.

On main at `bcccb21a57ea`, [the Instances route](https://github.com/kirodotdev/KiroCrew/blob/bcccb21a57ea5c76a679512a4a276905c99aad5e/src/kiro_crew/dashboard/routes/connections.py#L215) exposes session copy. The [cron CLI registration](https://github.com/kirodotdev/KiroCrew/blob/bcccb21a57ea5c76a679512a4a276905c99aad5e/src/kiro_crew/cli_parser_agent.py#L228) describes the existing cron surface. [The closure of #8077](https://github.com/kirodotdev/KiroCrew/pull/8077#issuecomment-6554580412) directs this design through a separate RFC.

The initial scope is one owner-initiated move on the source crew's existing outgoing Instances connection. Live sessions, running tasks, bulk operations, automatic takeover, command and script jobs, environment values, credentials, and machine-bound dependencies are outside this proposal. [#49223](https://github.com/kirodotdev/KiroCrew/issues/49223) tracks shared state and automatic takeover separately.

## Proposed decisions

| Decision | Options | Recommendation |
| --- | --- | --- |
| When does ownership change? | Source release before destination activation, or a cross-crew coordinator | Use source release first. Let the source finish an in-flight run before retry. Persist a fence and pending receipt together before the destination can activate. |
| What happens to occurrences due during a pending move? | Skip, replay, or ask the operator | Preserve recurrence and report that runs may have been missed during the interruption. Schedule the first eligible recurring run after activation. Leave an overdue one-shot paused for explicit action. Preserve an already paused schedule. |
| How does the operator recover an interrupted move? | Retry the original move, automatically fail back, or recreate the job on a reachable crew | Show a persistent Pending move and retry the original destination. If that destination is permanently gone, recreate the job manually only after verifying that it cannot execute the old schedule. If execution is still possible or unknown, keep the move pending. |

## Alternatives considered

Export/import leaves disabling the source to the owner and permits duplicate execution. Source-first release trades temporary downtime for a single eligible scheduler.

## Open questions

- Should source release precede destination activation?
- Should missed occurrences be skipped or replayed?
- What recovery should be available when the destination is permanently unavailable?

## Security considerations

Only the owner may initiate a move from the Schedule page in v1. The CLI, agent tools and Instances do not expose a move initiation action. Instances transports the authenticated request.

The destination uses its locally configured agent and approval policy. No source approval grant, trust level or model override transfers. Require the owner to select and confirm an available destination agent and its local approval mode before release. If the named agent is unavailable, stop and ask the owner to select an available agent. Never silently fall back to a more permissive mode.

The wire definition contains the prompt, schedule kind and expression or interval/one-shot time, recurrence anchor where applicable, time zone, paused state and destination agent identifier. Exclude local bindings, MCP server configuration, notification channels, credentials, model overrides and execution history.

## Design

1. Preview checks capability, protocol version and destination gateway identity through the existing authenticated Instances connection. Preview sends no prompt text. On confirmation, the destination validates the allowlisted definition but creates no runnable job. Both crews enforce their owner and local scheduling policies.
2. The source serializes the handoff with dispatch, including Run now, and compares the definition with the one the destination validated. If a run is claimed or the definition changed, the source retains ownership and asks the owner to retry. Release durably commits the pending receipt and the source's loss of dispatch eligibility together. The receipt binds the original schedule revision, destination gateway identity and transfer ID. Dispatch and source edits must continue to respect the release after a restart.
3. The destination checks the destination identity and definition fingerprint again. It commits the schedule and the acceptance receipt together before making the job eligible. An exact retry returns the original result, even if someone has since removed that job. Reusing a transfer ID with different content is a conflict. A replacement gateway under the same registry name cannot accept the pending move.
4. The source marks the move complete after it receives acceptance. Keep the source copy read-only and permanently fenced for the record. Retain the protected receipt and destination deduplication record for as long as the source can retry; deleting the schedule must not delete its deduplication record. Any future expiry requires a protocol that rejects expired transfer IDs. A lost response leaves a visible Pending move with the original destination and a retry action. If that destination never returns or can no longer accept the job, the move stays pending. v1 neither reactivates the source nor retargets the transfer. Manual recovery requires independently verifying that the original destination cannot activate or execute the old schedule, for example after permanently decommissioning it. The replacement is a new schedule, and the original source stays fenced. Any future cancellation must prove that the destination cannot activate the original transfer later.

### First eligible occurrence

At activation, use the destination clock and the existing scheduler's time zone and skip-date rules. For a cron expression, start at the first matching occurrence strictly after activation, including across DST changes. For an interval schedule, retain the interval and compute its first eligible tick after activation from the existing recurrence anchor. An interval job must not fire an overdue occurrence merely because its previous run timestamp was copied. Preserve a future one-shot timestamp. Put a one-shot already due at activation in a paused state that requires an explicit action. These are proposed rules for a transfer, independent of ordinary scheduler catch-up behavior.

The ownership guarantee concerns the two schedulers. Delivery and execution of external actions remain subject to the existing cron execution model.

## Existing handoff patterns

- [Session transfer](https://github.com/kirodotdev/KiroCrew/blob/bcccb21a57ea5c76a679512a4a276905c99aad5e/src/kiro_crew/dashboard/session_transfer.py#L40) carries a portable bundle over Instances and creates a new slot. Reuse the transport and destination validation pattern. Cron also needs a durable source release because both copies could run on their own.
- [Shared Crew typing takeover](https://github.com/kirodotdev/KiroCrew/blob/bcccb21a57ea5c76a679512a4a276905c99aad5e/src/kiro_crew/shared_crew/typing_lease.py#L143) serializes access to a composer in one gateway. Follow its explicit ownership model. A local typing lease expires, while a pending cron fence must survive a gateway restart and an ambiguous remote outcome.
- [Microsoft Teams activity deduplication](https://github.com/kirodotdev/KiroCrew/blob/bcccb21a57ea5c76a679512a4a276905c99aad5e/src/kiro_crew/teams/client.py#L729) uses activity IDs within a bounded replay window. A cron transfer likewise needs a stable ID, with a durable receipt because retry may follow a restart or a longer outage.

## Compatibility and privacy

Crews that lack the handoff protocol refuse preview while the source schedule retains ownership. Scheduler behavior for ordinary schedules continues as before. The receiving crew uses its own execution context and validates the incoming definition. Keep job history on the source. Exclude local bindings and credential fields from the wire schema, apply credential detection on both sides, and keep prompt text out of logs and receipts exposed to the UI. Before implementation ships, document receipt retention and downgrade behavior. A destination acceptance receipt must survive schedule deletion and restart while the source can still retry its transfer. Source recovery data stays in the protected cron store. Logging and the pending list need only identifiers and state.

## Verification and exit criteria

A local prototype verified two cases on two local gateways. After a committed destination write with a lost acknowledgment, the original retry returned the same destination job. When the connection dropped before destination acceptance, neither schedule was runnable until retry. Reloading the source and retrying then produced one destination schedule. Persistent recovery UI, metadata-only preview and the missed-occurrence policy are proposals in this RFC.

Implementation starts after a maintainer records the decisions above. The first runnable slice exits once tests cover concurrent moves, edits and Run now racing with release, a disconnected or replaced destination, a reused transfer ID with different content, retry after the destination job is deleted, both acceptance failure windows across restart, and a durable pending state. Exercise an actual authenticated Instances connection before promotion to an implementation PR. The user-facing slice exits once recovery is discoverable after reopening the Schedule page and the chosen cron-expression, interval, and one-shot policies pass boundary tests, including DST and skewed host clocks.
