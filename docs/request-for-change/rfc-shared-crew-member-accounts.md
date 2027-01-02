---
title: Invite-only member accounts for self-hosted Shared Crew
summary: "At `e4f42eeb6`, Shared Crew attributes work without a local account store. [#55320](https://github.com/kirodotdev/KiroCrew/issues/55320) proposes invite-only local accounts and compares them with reusable IdP setup for separate teams."
status: draft
author: uuspiders
created: 2026-12-18
last-audited: 2026-12-19
audited-at: e4f42eeb6
doc-pr: null
implementation-prs: []
tracking-issues: [55320]
supersedes: []
superseded-by: []
---
# RFC: Invite-only member accounts for self-hosted Shared Crew

- Status — Draft for [#55320](https://github.com/kirodotdev/KiroCrew/issues/55320). A local prototype exists outside this proposal.
- Decision requested — Should the dashboard accept invite-only local credentials for one trusted team per Crew, or should we pursue reusable identity provider integration first?
- Scope — Shared Crew preview, dashboard authentication and Settings → People.

## Summary

We propose an optional sign-in method for a team operating its own Crew behind internal HTTPS. The owner invites a colleague, the colleague sets a password and the dashboard verifies the session before handing a principal to Shared Crew. The owner can revoke that account within this Crew. This would make the gateway responsible for local credentials, a new responsibility that needs explicit maintainer approval.

## Motivation

### What happens when a second team joins?

Suppose engineering and finance use the same company login. Both teams want a Crew, but neither should see the other team's discussions. At `e4f42eeb6`, the [first-share dialog](../../website/src/pages/settings/TailscaleInvites.tsx) uses `sharedCrew.first_share_body` to warn that teammates see every session and Crew memory. The [Shared Crew spec](../system-specs/modules/shared-crew.md) explains that Mine filters the list and All still reaches every session. Some controls and personal data remain owner-only.

We would give these teams separate deployments with separate data homes, service credentials and access policies. A second instance only helps if the host also enforces those boundaries. The [accepted execution and roles design](rfc-per-person-execution.md) for [#27006](https://github.com/kirodotdev/KiroCrew/issues/27006) would let a task run as its requester. Its proposed member and viewer roles both include `sessions.read_all`. That design alone would not separate the departments' histories.

### What setup can the team owner do independently?

We cannot require everyone to use Tailscale, AWS Session Manager or Kiro Relay. Even where a company identity provider (IdP) exists, a new HTTPS origin may require a callback registration, a group mapping or a central administrator's approval. Those steps depend on the IdP and the organization's policies. Both designs still require deploying and operating each Crew.

Our goal is for an authorized team owner to bring a second Crew online and invite its first colleague without a new identity administration request. Where delegated IdP setup achieves that goal, it also avoids local password custody. Where it cannot, we propose local accounts for small teams whose owners can manage recovery and offboarding.

### Existing boundary

At `e4f42eeb6`, [dashboard/token_auth.py](../../src/kiro_crew/dashboard/token_auth.py) dispatches the SSM listener through `token_auth_middleware`. [dashboard/ssm_gate.py](../../src/kiro_crew/dashboard/ssm_gate.py) uses `SsmGate.owns` to distinguish a forwarded connection from an owner's loopback browser. This gives us a precedent for separating transports. Local password custody adds a new responsibility, including recovery, throttling and storage compatibility. We seek a decision on that responsibility before asking for an implementation review.

## Goals

- Invite, identify and revoke one person without changing anyone else's credentials.
- Keep existing dashboard authentication and teammate restrictions intact.
- Make the additional listener optional, auditable and easy to turn off.

## Non-goals

No public registration, separate tenants, per-session privacy, new roles, hosted identity service or changes to the owner's login. No automatic association by display name or email. The proposal does not promise to stop an already running agent or undo actions it has taken.

## Design

### Operator setup and trust boundary

Keep the feature off by default. Require Shared Crew preview and a literal `dashboard.shared_crew.members: true`. Bind a separate IPv4 loopback listener on `members_port` (proposed default 5478). Refuse port collisions and origins disallowed by governance. Never fall back to the owner listener. With preview off, expose no member routes or listener.

For a team deployment, configure `members_public_origin` with one HTTPS origin. The operator runs a same-host TLS reverse proxy that forwards only to the member port, preserves Host and Origin, supports WebSockets, appends the real peer to the forwarded address chain and suppresses invitation secrets in logs. Allow HTTP only for loopback development. Document that a browser cookie is scoped by host and path across ports. Use a dedicated hostname for team deployments.

The accepted socket selects the gate. Headers never establish a member or local owner. Reject internal calls and dashboard credentials as substitutes for a member session. Validate Host and Origin for forms and WebSockets under the dashboard's existing protections. If policy changes, withdraw admission without exposing the owner authentication path.

### Keep admission separate from attribution

The dashboard gate would verify the session and supply the account identity. Shared Crew would continue to attribute and schedule work using the verified principal. Keep the credential store and password checks behind the gate. An account grants access to one instance only. A link or session issued by Crew A must fail on Crew B, including when both owners chose the same username or listener port. Give each deployment its own secrets and hostname.

### Onboarding and account state

In Settings → People, the owner acknowledges the existing first-share warning, names the intended recipient and creates an expiring link. Return the secret once. Until redemption, possession of the link is sufficient to claim the account. Show the recipient name and ask for a unique username and a password. Atomically consume the invitation and create a stable random account ID. A concurrent redemption must fail.

Use an owner-readable file under the Crew vault for a single gateway writer. Persist a versioned schema with salted scrypt hashes, token digests and expiry times. Never persist plaintext passwords or bearer tokens. Reject unknown formats without replacing the file. Write atomically before publishing state. Proposed limits are 64 accounts, 64 open links, 24 hours per default invitation, 20 hours per session and 16 sessions per member.

### Identity, permissions and revocation

Map the account ID to a human principal through the same identity pipeline as other teammates. [shared_crew/identity.py](../../src/kiro_crew/shared_crew/identity.py) owns `derive_principal`. [shared_crew/teammate_access.py](../../src/kiro_crew/shared_crew/teammate_access.py) owns `is_owner_only_for_teammates`. Keep Terminal, private desktop controls, the owner's Kiro memory and member administration restricted. Do not add per-channel exceptions for ordinary teammate actions.

If the policy proposed in #27006 lands, use its role resolver and owner-managed mapping. A self-chosen username must never select an OS account through `same_login`. Require an explicit operator mapping keyed by the verified account identity. With run-as enabled, an unmapped identity may only use the configured guest account when policy permits it. Otherwise refuse execution. Never fall back to the gateway account. This proposal introduces no parallel role database.

Disabling or deleting an account, or resetting its password, invalidates all sessions and closes dashboard sockets. Recheck long-lived connections at least every 15 seconds. On disable or delete, mark the account principal revoked for the live queue. [shared_crew/admission_gate.py](../../src/kiro_crew/shared_crew/admission_gate.py) already checks `access_set.principal_removed` in `AdmissionService._revalidate`. Reject work reaching that check while revoked. Re-enabling permits a fresh login and clears the mark. A repeated enable must preserve existing sessions. New accounts never inherit a deleted account's identity.

Revocation is local to the account and instance. It leaves separately granted access through another provider or another Crew intact. The owner must review those paths independently. Stopping running jobs, transferring assets and pausing schedules are separate decisions under [#40775](https://github.com/kirodotdev/KiroCrew/issues/40775).

## Migration plan

Before implementing any phase, record the maintainer decision on local credentials in this RFC. If the decision favors an IdP integration, stop here and carry the deployment requirements to #40775.

1. **Identity and storage.** Blocked on the local credential decision. Introduce the gated schema and account store without exposing a listener. Exit when a concurrent join creates exactly one account, unknown formats survive writes unchanged, and disabling the preview leaves startup unchanged.
2. **Listener and owner API.** Blocked on approval of the proxy contract and revocation semantics. Ship admission and owner management together. Exit when tests demonstrate port isolation, owner-only route parity, queue refusal, socket closure and session invalidation across a restart. Prove that a link and session from one instance fail on a second instance and revoking a user on one leaves the other unchanged. Verify TLS, forwarded addresses and WebSocket upgrades through a real proxy before recommending team deployment.
3. **People and documentation.** Expose the opt-in controls, recovery steps and deployment guide. Exit when an owner can invite, disable, re-enable and delete a teammate in a browser, a different teammate remains signed in, and a failed refresh preserves the invitation draft.

Each phase may stop without enabling the next. No existing identity is migrated. Disabling the listener and restarting restores the original access paths. Leave the vault file untouched on rollback. Document that any unexpired sessions must be revoked before reactivation if the operator intends a permanent shutdown.

## Backward compatibility

Existing configurations need no edit. Clients that do not recognize the new identity source should retain a generic teammate label. Preserve existing SSM, Tailscale, Relay and local-owner behavior. Reserve an explicit migration for any incompatible store revision.

## Security considerations

A local account authenticates possession of credentials issued by this Crew. It cannot certify employment. Only enable this method where organizational policy permits locally managed access. Require the owner to confirm the sharing scope and responsibility for removing leavers. A password reset must end existing sessions. Rate-limit recovery attempts and keep secrets out of logs, including reverse proxy access logs.

Teammates share sensitive sessions, memory and agent capabilities on one host. Invite only people trusted with that level of access. Use HttpOnly and SameSite cookies, with Secure on HTTPS. Apply per-account and per-address backoff with bounded memory, and return the same failure to unknown users and wrong passwords. Account throttling can temporarily lock out a legitimate user. Audit administrative actions without recording credentials. Document offline password guessing risk after a vault compromise, owner-led recovery and the effect of restoring old backups.

## Alternatives considered

Compare the same two-team deployment under each option. Include both adding a team and removing a person who belongs to both teams.

| Decision | Local invitation per Crew | Company IdP as proposed in #40775 |
|---|---|---|
| Add the second Crew | Enable the listener, set its origin and invite locally. | Register or reuse a client, authorize the new origin and map the team's group. Delegation may automate these steps. |
| Establish identity | The recipient proves possession of an invitation and then a password. | The issuer verifies a company identity. Each Crew must check that the person belongs there. |
| Recover a login | Each owner handles recovery for their instance. | The IdP handles credential recovery centrally. |
| Remove a leaver | Each owner must revoke every applicable account. | One directory change can cover several Crews, subject to revalidation and session expiry. |
| Ongoing cost | Crew maintains a credential store, abuse controls, upgrades and recovery. | Operators maintain issuer trust, group assignments, callback rules and availability. |

Prefer an IdP when central revocation is required or the organization can delegate setup. The local option saves coordination only where a central request would otherwise be necessary. It can cost more as memberships overlap. A deployment comparison should count administrator handoffs and measure the time to first sign-in and to complete revocation across both Crews. No performance or cost savings are assumed here.

Teams already using Tailscale, SSM or Relay can continue to use them. A single password shared at a proxy cannot support individual attribution or revocation. Hosting both teams on one Crew with department-specific data access would require a separate design for session and memory visibility.

## Open questions

1. Should Crew accept local password custody, or require a verified external identity provider?
2. Is a loopback listener behind a same-host HTTPS proxy an acceptable supported deployment?
3. Should disabling permanently cancel outstanding work even if the account is enabled again before dispatch? Should operators have a separate action for running work?
4. Should recovery use a one-time reset link so the owner never chooses a teammate's password?
