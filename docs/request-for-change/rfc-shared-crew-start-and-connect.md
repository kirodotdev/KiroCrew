---
title: Let selected members start an offline Shared Crew from the desktop switcher
status: draft
author: takashi-uchida (drafted with Codex)
created: 2026-12-16
last-audited: 2026-12-16
audited-at: 5b9f7aa211
doc-pr: null
implementation-prs: []
tracking-issues: [53267]
supersedes: []
superseded-by: []
---
# RFC: Let selected members start an offline Shared Crew from the desktop switcher

Draft · 16 December 2026 · [Issue #53267](https://github.com/kirodotdev/KiroCrew/issues/53267)

## Summary

The first teammate back after an idle shutdown should be able to select
**Start and connect** in the desktop Crew switcher. The owner decides who
may do this. Looking at a Crew, refreshing the list or reopening the app
must never start a billable host.

**Decision requested.** Agree on the boundary between the switcher, an
always-available service that authorizes a start, and a hosting provider
that can start one existing Crew. Approve a contract study with a fake
provider first. Production rollout depends on a supported hosting service
and a maintainer's approval of the new permission.

## Motivation and current behavior

A team shuts down its shared development host between sessions to reduce
idle costs. The next teammate knows which chat to resume, but the owner
is away. A separate launcher can start the machine. The teammate still
has to switch apps, wait for the gateway and find the Crew again.

The [maintainer response](https://github.com/kirodotdev/KiroCrew/issues/53267#issuecomment-7734787639)
identifies two dependencies. [#45724](https://github.com/kirodotdev/KiroCrew/issues/45724)
covers on-demand hosting. [#46196](https://github.com/kirodotdev/KiroCrew/issues/46196)
covers how to describe a host that is starting. This proposal defines
who may initiate that transition and when to resume a connection.

At [5b9f7aa211](https://github.com/kirodotdev/KiroCrew/tree/5b9f7aa211678c168ca1046b2fed1b9b2993e3d3):

- In [useRelayViewerCrews.ts](../../website/src/hooks/useRelayViewerCrews.ts),
  `useRelayViewerCrews` reads the list. `relayCrewStatusText` combines
  `isRelayCrewOnline`, presence and last-seen time. A stale tunnel alone
  cannot tell us whether starting a host is safe.
- `openRelayCrewTab` selects an opening path. `openRelayCrewInBrowser`
  shares a pending open in that client. Two independent clients still
  need one authoritative decision about starting a host.
- [prevent_sleep.py](../../src/kiro_crew/dashboard/server_runtime/prevent_sleep.py)
  calls [shared_use_wants_awake](../../src/kiro_crew/shared_crew/host_power.py)
  while the gateway runs. A stopped gateway cannot receive a start request
  or decide whether an old grant is still valid.

## Goals and limits

- Let an authorized member start one already-enrolled Crew using their
  existing sign-in. Keep connection rights and billing authority distinct.
- Start at most once when multiple users click, a response is lost or a
  client retries. Give every authorized caller a useful progress state.
- Preserve the ordinary connection path and access checks.

The first release covers desktop and explicitly enrolled relay Crews.
It excludes waking arbitrary laptops, creating a new deployment, choosing
instance types, managing provider credentials in the desktop app, stopping
a shared host or changing idle and active-work policies. No chat message,
scheduled job, background refresh or agent tool may request startup.

## Design

### What the member sees

The owner enables member startup for a single Crew and selects existing
members. The owner sees the provider's billing and shutdown policy when
enrolling. All member grants start off. Show the affected Crew name and a
cost notice beside the action, for example:

> **Development Crew · Stopped**\
> Starting this host may incur charges for the owner.\
> **Start and connect**

| Authoritative state | Switcher behavior |
|---|---|
| Connected | Open normally. Send no start request |
| Stopped, authorized and supported | Offer the explicit action with its cost notice |
| Stopped without a grant, or unsupported | Preserve the ordinary offline view |
| Starting | Show progress. **Connect when ready** follows the existing attempt |
| Host running, relay unavailable | Show **Waiting for connection** and retry discovery only |
| Stopping, unknown or conflicting state | Offer **Check again**. Disable startup |
| Failed | Show a safe reason. Offer a fresh start only after confirmed stop |

On success, open the same Crew through its usual connection flow. Restore
the user's previous chat only if still accessible. Otherwise show the
Crew landing page. Never resend a previous message. If the user switches
away, stop automatic focus changes and show a ready indication instead.
**Stop waiting** cancels only that client's wait. It cannot stop anyone's host.

### Where authority lives

The following interfaces are proposals. A deployment needs an available
authorization service outside the sleeping host. It must be able to read
current membership, owner grants and provider enrollment while the Crew
is offline. If the only copy lives on the host, disable this capability.

- Bind an enrollment to tenant, immutable Crew identity, owner, provider
  deployment and generation. Only the owner can enroll it or grant and
  revoke startup. A display name or a recycled machine ID is insufficient.
- Bind a grant to the enrollment generation and a stable member identity.
  Require both current membership and this grant. Remove the grant on
  member removal. Rejoining, transferring ownership and replacing the
  enrollment require new grants. Ordinary host replacement within the
  same deployment preserves enrollment.
- Keep provider authority with the hosting service. A client supplies
  only the Crew reference and an opaque request ID. Reject client-supplied
  destinations, commands, provider credentials and resource selections.
- Recheck authorization before accepting a start and at dispatch. Serialize
  revocation with dispatch authorization. Revocation before dispatch cancels
  that caller's pending request. A separately authorized waiter must explicitly
  request a start if the original dispatch was canceled. Once dispatched,
  revocation cannot guarantee a billing reversal. Never stop a shared host
  on revocation. Recheck membership again on connection.

### Minimal service contract

| Proposed operation | Effect |
|---|---|
| Read availability | Return a caller-specific action and coarse state. Omit unsupported fields for older deployments. The read has no start side effects |
| Request start with a request ID | Authenticate the caller, check policy and billing limits, then return an existing operation, a new operation or a refusal |
| Read operation | Reauthorize the viewer and return phase, safe failure reason and suggested next check. An operation ID alone conveys no authority |
| Resolve current connection | Use ordinary discovery for the enrolled Crew and require normal admission. Never return a session token in a start response |

Treat list results as hints. Enforce a deliberate user action through the
authenticated desktop command path. Protect the mutation with the platform's
normal request integrity checks. Keep it out of agent-facing interfaces.
Rate-limit attempts by principal and deployment. Never turn a read into a
mutation on a cache miss.

### One deployment, one start

1. The desktop creates a request ID for the explicit click. A retry after a
   lost reply reuses it. The service binds it to the authenticated caller,
   Crew and generation. Reject conflicting reuse.
2. Under a durable per-deployment lock, reconcile provider state. If ready,
   return the connection path. If starting, return that operation. If
   stopped and authorized, atomically store a pending operation, reserve
   any budget and enqueue one dispatch. Enforce a single active operation
   per deployment across service replicas.
3. The dispatcher checks the generation and current authority, then passes
   the durable operation ID as the provider idempotency key. The provider
   must implement an idempotent transition to running or equivalent atomic
   behavior. Exclude providers that cannot safely recover a lost response.
4. A timeout leaves the operation pending reconciliation. Recover by looking
   up the same provider operation. Never blindly enqueue another start.
   Reject late updates from an earlier generation. Retain deduplication
   records for at least the provider retry window and reject expired
   requests. Do not expire an unresolved operation into **Stopped**.
5. Host readiness alone is insufficient. Require a live connection for the
   enrolled Crew and a fresh authorization check. A provider reporting
   running while the relay is offline calls for connection recovery only.

Example with two members:

```text
Alex     -> service    Start and connect, request A
Service  -> provider   Start deployment, operation 42
Sam      -> service    Start and connect, request B
Service  -> Sam        Starting, follow operation 42
Alex     -> service    Retry request A after a lost reply
Service  -> Alex       Starting, follow operation 42
Provider -> service    Running, waiting for the Crew relay
Desktop  -> relay      Each client opens the Crew under its own identity
```

### Errors and cost controls

Use bounded polling with backoff and jitter. Honor provider retry guidance.
After a suggested two-minute foreground wait, offer **Keep waiting** and
**Stop waiting**. The service continues reconciliation independently.
Do not invent a time estimate. Show a cost warning if a host may be running
without a usable relay. Notify the owner through an existing supported
operational channel if startup exceeds the provider's readiness deadline.

The hosting service owns budget limits, a bounded policy for failed starts
and shutdown behavior. Enroll only deployments with a recovery policy for
an unreachable but billable host. A repeated click must neither extend a
running lease nor reset an idle timer. A start must respect an owner stop
in progress. Do not restart automatically after an intentional shutdown.

## Migration plan

1. **Contract study.** Add a fake provider and a written state-transition
   matrix. Record the verdict and supported provider guarantees in this
   RFC in the same PR. **Exit:** concurrent requests, lost replies, a
   dispatcher restart and delayed status events produce one simulated
   start. Listing and polling produce zero. No cloud resources are started.
2. **Authorization and provider integration.** Blocked on questions 1 and 2,
   the study and an available hosted control service. Keep enrollment off
   by default. **Exit:** stale grants, changed deployments, membership
   removal and owner stop all block dispatch. A lost provider response
   reconciles without a second allocation. No provider secret reaches a client.
3. **Desktop experience.** Blocked on phase 2 and question 3. Add the
   action, cost notice, progress and recovery behind a capability check.
   **Exit:** two clients can join one start, each receives independent
   admission, and canceling one wait leaves the other intact. A connected
   Crew opens as before. An unmodified provider shows no new action.
4. **Owner opt-in pilot.** Start with a cost-capped test deployment after
   explicit approval. **Exit:** record observed start count, time to
   connection, failed-start cleanup and revocation behavior. Verify that
   disabling enrollment prevents further starts without interrupting work.
   Expand only after review of those results.

## Backward compatibility and rollback

Keep additions optional. Clients that do not recognize startup metadata
continue to use ordinary discovery. A newer client receiving no capability
does the same. To roll back, reject new starts at the service, cancel
undispatched work, reconcile dispatched operations and hide the action.
Leave existing hosts and ordinary membership untouched.

## Security considerations

Treat startup as authority to spend the owner's resources. Log grants,
revocations, dispatch decisions and outcomes with timestamps, actor,
deployment generation and opaque operation ID. Exclude tokens, credentials,
private host details and chat contents. Verify tenant ownership on each
read and write. Avoid disclosing whether an inaccessible Crew exists.
Audit denied attempts and rate-limit repeated failures.

## Alternatives considered

- **Keep the host running.** Removes the startup delay at the cost of
  paying for idle time.
- **Use an external chat shortcut.** Works for a team with its own
  automation, but requires a separate permission list and a manual return
  to Crew. It remains a useful fallback for unsupported providers.
- **Start on selection or refresh.** Restoring tabs, refreshing state or
  opening a list could spend money without an explicit user decision.

## Open questions

1. Which service can authoritatively check membership and owner grants
   during downtime, including revocation and ownership transfer?
2. Which hosting provider can guarantee idempotency, cost control and
   recovery when the relay never connects? Does #45724 supply that contract?
3. Can #46196 consume the same operation state, and should the desktop
   wait in the background by default after the foreground timeout?
