---
title: Team-funded model API access in Shared Crew
status: draft
author: takashi-uchida (drafted with Codex)
created: 2026-12-17
last-audited: 2026-12-17
audited-at: 682de1e992
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---
# RFC: Team-funded model API access in Shared Crew

Draft · 17 December 2026 · Related Terminal use case [#54099](https://github.com/kirodotdev/KiroCrew/issues/54099)

## Summary

Alex and Sam run OpenCode under separate OS accounts. Their team pays
for model calls through one organization account. The Crew owner wants
to see each person's usage and withdraw Sam's access without rotating
a key on every laptop. Give each approved member permission to request
inference through a gateway. Only the gateway holds the upstream key.

OpenCode is the first client to evaluate. Compatibility, provider terms
and the security boundary still need review. This draft enables nothing.

## Motivation and current behavior

A shared shell profile gives anyone who can read it a reusable credential.
A shared login also hides who spent the budget. Keep the person visible
from sign-in through settlement of each call.

At `682de1e992`, under `src/kiro_crew/`, two paths inform this design.

- In `acp/harness/opencode.py`, `OpencodeLaunch.resolve_spawn` calls
  `_wrapped_opencode_read_back` to check the resolved configuration.
  That check does not establish that a standalone CLI can safely use a
  team endpoint. Test the actual client separately.
- In `dashboard/handlers/mediated_secrets.py`,
  `api_mediated_secret_request` calls `perform_mediated_request` in
  `secrets_mediation/dispatch.py`. After dispatch it waits for a deadline
  and returns a fixed withheld result. Model clients need generated text.
  Preserve that contract and isolate the new response path.

Follow [per-person execution](rfc-per-person-execution.md). Personal
logins, cloud credentials, SSH keys and person-specific Connection tokens
remain outside the pool. [Host credential vending](rfc-host-credential-vending.md)
addresses different operations.

## Goals and limits

Start with one approved inference operation from an authenticated,
interactive session. Require an organization-issued key whose contract
permits team use through a proxy. Exclude arbitrary HTTP, generic secret
retrieval, autonomous jobs, MCP and shared chat delegation.

Keep `agent.provider` and harness selection unchanged. Respect the
[provider boundary](../system-specs/oss-fork-boundaries.md). This proposal
does not resolve [provider choice](rfc-pluggable-model-providers.md).
If the boundary requires an amendment, wait for approval before integration.

## Design

### Owner and member experience

In **Team APIs**, the authorized Crew owner adds a dedicated key through
a private settings form. Show the provider, data destination, allowed
models and monthly limits before enabling it. Start with no grants.
Select individual members or explicitly select all current members.
Save the resolved membership IDs. Joining or rejoining requires approval.

Alex selects **Use team budget** for a session and sees the destination,
remaining personal allowance and reset time. Sam can use the same route
under a separate allowance. Denials explain whether access expired, a
limit was reached or the client is unsupported. Never silently switch
to personal billing. An API grant gives no Terminal access.

### Request path

1. Bind a short-lived local adapter to a signed-in Crew session and
   its verified OS identity. Use a private per-session socket with OS
   peer checks and an authenticated channel to the gateway. Require
   session isolation for any client-facing HTTP bridge. A loopback port
   alone cannot identify the caller. Refuse shared accounts and clients
   that cannot meet these requirements.
2. Derive Crew, member and session from the authenticated channel.
   Reject caller-supplied identity. Check active membership, session,
   source permission, grant version and model on every call. Reserve
   budget and recheck authorization immediately before dispatch.
3. Construct a fresh request from allowed fields. Pin the HTTPS origin,
   path and method in a reviewed adapter. Enforce TLS verification,
   egress restrictions, input size, output token and rate limits.
   Reject redirects, unknown fields, extra tools and caller-controlled
   URLs. Discard incoming headers and attach the key only on egress.
4. Initially buffer a bounded response. Return only validated model
   output and approved usage fields. Reject malformed or oversized
   responses and known key echoes. Map failures to fixed errors.
   Omit upstream headers, traces and raw errors. If a client requires
   streaming, leave it unsupported pending a separate review.

### Accounting and revocation

Use one durable ledger per Crew with UTC calendar months. Atomically
reserve the maximum billable cost against both team and member caps,
including pending calls. Require a reviewed price schedule and bounded
billable units. Refuse unknown pricing or unavailable storage. With
$3 left, two simultaneous requests costing at most $2 each admit only
one. If it costs $0.50, the remaining balance becomes $2.50.

Settle once by request ID using trusted usage. Keep uncertain charges
reserved in their original month across disconnects and restarts until
reconciled. Never retry an ambiguous dispatch automatically. Freeze the
route on a cost overrun. Display estimates separately from provider
invoices. Use a dedicated provider project and upstream spending limits
where available. Crew cannot cap outside charges.

Revocation increments the grant version, blocks queued work and closes
affected adapters. Cancel active calls where possible and suppress late
output. Sent data and incurred costs cannot be recalled. Ending a shell
invalidates its adapter. Revoking only API use leaves the shell open.

## Migration plan

Record findings and reproducible tests in this RFC after each stage.

1. **Offline prototype.** Use a fake provider and synthetic keys.
   Pass when cross-member, cross-Crew, stale-session, redirect and
   malformed requests fail, and a reflected test key reaches neither
   client nor logs. Verify existing withheld responses are unchanged.
2. **Disabled gateway.** After questions 1 and 2, test grant changes,
   concurrent reservations, duplicate settlement, restart, month
   rollover and revocation during dispatch. Pass when no stale request
   starts, no late response is delivered and balances reconcile.
3. **Opt-in client trial.** After question 3, record the exact OpenCode
   version and configuration with a fake upstream. Verify two isolated
   users, project overrides, response handling and denial without
   fallback. Enable a real pilot only after all checks and explicit
   owner consent. An incompatible client stays disabled.

## Backward compatibility and rollback

Default off. Import no existing credentials. Disabling the route closes
adapters and blocks new requests while preserving settlement records.
Existing personal workflows and Terminal permissions remain unchanged.

## Security considerations

Encrypt keys at rest under a gateway-only identity separate from member
accounts. Offer replacement and deletion without readback. Rotation
invalidates old adapters. On suspected exposure disable the route,
revoke the key at the provider, investigate usage and issue a fresh key.
Deleting the local secret alone cannot revoke it upstream.

Trust the gateway administrators and the approved provider. A malicious
provider could encode a key in model output or timing. Filtering cannot
exclude that channel. Disclose prompt and code transfer before consent.
Any program running within an authorized session could spend its allowance,
including a modified project plugin. Review shared configuration and
isolate client state. Never promise that only OpenCode can make calls.

Audit changes, denials and usage with time, actor, Crew, opaque request
ID, model, units, cost and outcome. Restrict members to their own usage
and owners to their Crew. Apply retention limits. Exclude prompts,
outputs, keys, headers and adapter credentials.

## Alternatives considered

Individual provider accounts work when the organization supports them.
They require separate provisioning. A shared environment variable is
easy to deploy but lets members bypass revocation and budget controls.
An existing enterprise inference gateway can replace the upstream
adapter if it enforces equivalent identity and accounting guarantees.

## Open questions

1. Will maintainers approve the narrow trusted-response path under the
   current provider boundary, and who reviews destinations and terms?
2. Which hosts can isolate sessions and protect key storage, and who
   may reconcile unresolved reservations with provider records?
3. Which OpenCode version and provider pair can use this route without
   persisting a reusable credential, requiring streaming or falling back
   to a personal account?
