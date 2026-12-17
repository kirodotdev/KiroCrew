---
title: Per-member access to the integrated Terminal in Shared Crew
status: draft
author: takashi-uchida (drafted with Codex)
created: 2026-12-17
last-audited: 2026-12-17
audited-at: 682de1e992
doc-pr: null
implementation-prs: []
tracking-issues: [54099]
supersedes: []
superseded-by: []
---
# RFC: Per-member access to the integrated Terminal in Shared Crew

Draft · 17 December 2026 · [Issue #54099](https://github.com/kirodotdev/KiroCrew/issues/54099)

## Summary

Alex and Sam share a chat about a failing test. Alex needs to rerun it
interactively in the same checkout. Sam only needs the conversation. The
Crew owner should be able to give Alex an **Open Terminal** action in the
desktop app, then withdraw it without interrupting Sam or the shared chat.
Alex uses the existing Crew sign-in throughout.

**Decision requested.** Allow a Crew owner to select individual members
within a role that permits interactive shells. Require a distinct OS account
for each recipient. Approve the authorization and revocation tests first.
Keep the feature unavailable on hosts that cannot enforce those conditions.

## Motivation and current behavior

Today a teammate may need a separate AWS login and Session Manager connection
to run a command directly. The [maintainer response](https://github.com/kirodotdev/KiroCrew/issues/54099#issuecomment-7761080998)
calls out the missing decision about who may open Terminal. The
[accepted per-person execution design](rfc-per-person-execution.md)
already specifies whose account should run it. Its phase 4 is a dependency
for opening a real teammate shell.

Source review at [682de1e992](https://github.com/kirodotdev/KiroCrew/tree/682de1e9922dc94575677bdeec57048931f7c907):

- [useTerminalRestoreProbe](../../website/src/shell/boot/terminalRestore.ts)
  excludes relayed panes when computing whether Terminal is enabled.
- [is_owner_dashboard_request](../../src/kiro_crew/dashboard/handlers/source_providers.py)
  calls [teammate_passes_owner_gate](../../src/kiro_crew/shared_crew/teammate_access.py).
  The latter excludes owner-only operations. The terminal prefixes cover
  both the integrated routes and the [external launcher](../../src/kiro_crew/dashboard/handlers/external_terminal.py).
- [terminal_routes.py](../../src/kiro_crew/dashboard/handlers/terminal_routes.py)
  checks owner access in `api_terminal_create`, `api_terminal_list` and
  `api_terminal_delete`. [api_terminal_ws](../../src/kiro_crew/dashboard/handlers/terminal.py)
  checks it on WebSocket open and can replace an existing attachment.
  `poll_terminal_titles` also handles command names and working directories.
  Authorization must cover those updates as well as keystrokes.

## Goals and limits

- Keep access off for every teammate until the owner opts in for that person
  and Crew. Preserve existing owner behavior.
- Let an approved member use an interactive shell in a workspace their own
  account can access. Keep each member's terminal streams private in Crew.
- Enforce withdrawal on active connections, queued work and reconnects.

The first release covers signed-in desktop relay members on hosts supporting
per-person execution. Exclude external terminal launching, guest and anonymous
connections, managed-environment administration, agent-initiated commands,
terminal sharing and automatic account provisioning. The grant supplies no
cloud credentials, elevated OS privileges or additional file permissions.

## Design

### Owner and member experience

In **People**, the host owner selects Alex and checks **Allow integrated
Terminal**. Show the effective account and workspace before confirmation.

> **Give Alex terminal access to Development Crew?**
>
> Commands will run as `alex` in `/srv/project`. Alex can run programs,
> use credentials available to that account and modify files it can write.
> Other people may run code changed in shared files.
>
> **Allow access** · **Cancel**

If the host has only a shared service account, disable the action and explain
what setup is missing. If the workspace is inaccessible, refuse to open it.
Never change file permissions or switch to the gateway account to make it work.

Alex sees **Open Terminal** with the account and Crew name. Sam sees no
launch action. Neither user's terminal IDs, tab titles nor output belong in
shared chat history. After revocation, Alex sees **Terminal access ended**.
The chat remains available while Alex is still a member.

### Using a team model API

Terminal and model API grants are independent. Suppose Alex and Sam both
have shells, and only Alex may use the team budget from OpenCode. A separate
gateway would check Alex's identity on each request and hold the organization
key outside both accounts. Never copy a personal login, a person's Connection
token or the team key into a shared checkout or shell startup file.

Withdrawing API access leaves the shell open. Ending Terminal access also
invalidates that terminal's route to the API. An API grant cannot open a
shell. This example depends on a separately approved gateway design. Terminal
can ship without it and must never supply a key as a fallback.

### Authorization on the host

Extend the fixed rights list in the [one-role design](rfc-per-person-execution.md)
with a proposed `terminal.open` right. A right makes a role eligible. An
owner's per-member selection further narrows it. No built-in teammate role
gets the right automatically. A selection cannot add a second role or
override a denial. With roles disabled, preserve today's owner-only behavior.

For each teammate operation the host must verify all of the following:

1. An authenticated relay principal is a current member of this Crew.
2. Terminal is enabled, organization policy permits it, and the current
   role includes `terminal.open` with `run_as: self`.
3. The host owner's grant matches the Crew, identity issuer and subject,
   membership generation and effective account binding.
4. The runtime can isolate that account, enforce process limits and start
   with a clean environment. Refuse shared, privileged or ambiguous mappings.
5. For an existing terminal, its principal, Crew and grant generation match
   the caller's current authorization.

Use server-issued identities throughout. Keep grants in protected host
policy storage outside the workspace. Only a verified host owner may mutate
them. A general settings or people-management right cannot grant a shell.
Use conditional updates so a stale People page cannot undo a revocation.
Changing the account or role, removing membership or disabling the feature
invalidates prior selections. Rejoining or re-enabling requires fresh consent.

Return an effective capability to the requesting client for display.
Enforce the decision independently on the host. Leave the general owner
gate intact. Add a dedicated check only to the enumerated integrated
operations. Unclassified routes stay closed to teammates.

| Operation | Required behavior |
|---|---|
| Create | Reserve under the caller's grant generation. Recheck before spawning and before publishing the terminal. Tear down a losing race |
| List, restore, title, directory and history | Filter before serialization. Never restore a tab across identities, even on the same desktop |
| Attach, reconnect or replace a socket | Check ownership before replacing a live socket or sending buffered output. A foreign ID behaves like an unknown ID |
| Input, output, resize and close | Check the live generation before each delivery. Drop stale queued frames and reject foreign operations |
| Completion, selection redaction and external launch | Keep owner-only in the first release. Hide dependent actions and disable selection export for teammates |

The [terminal session ownership proposal](rfc-terminal-session-ownership.md)
addresses competing browser attachments. A tab identifier or resume credential
cannot substitute for the authenticated person. Preserve the existing
attachment checks after the person check. Keep the existing owner interface
scoped to owner terminals. Owners can revoke grants without reading a
teammate's terminal through Crew.

### Revocation and failure handling

Use one authoritative host for each Crew in the first release. Serialize
revocation, attachment and frame admission against the same grant generation.
First fence the old generation against new work. Persist the withdrawal,
discard queued data and close the member's sockets. Tear down the affected
pseudo-terminals (PTYs) and their supervised process groups. Confirm success
only after cleanup. If cleanup fails, keep the grant denied, report cleanup
pending to the owner and retry. Never close an unrelated PTY.

If policy storage or identity checks fail, deny new access and suspend
affected streams. Before resuming, reconcile authoritative membership and
grants. On restart, discard old handles and reconcile orphaned processes
before accepting sessions. A host without reliable membership invalidation
must leave this capability disabled.

Revocation stops further terminal access through Crew. It cannot retract
bytes already delivered, undo file changes or recall credentials a user
copied. A detached process outside the supervised group may survive.
Operators need separate OS controls for those risks.

## Migration plan

Each step is a separate PR. Steps 1 and 2 can ship without exposing a shell.

1. **Authorization tests.** Use simulated principals, fake PTYs and two
   members with the same role. Record results in this RFC. **Exit:** Alex
   alone passes after selection. Forged identities, roles off, global denial,
   stale grants, foreign terminal IDs and external launch all fail.
2. **Host enforcement.** Blocked on question 1. Add the policy store and
   generation checks behind a disabled capability. **Exit:** deterministic
   tests revoke during creation, socket replacement and queued output.
   No stale frame reaches a client, Sam's PTY survives, and removing then
   re-adding Alex restores no access.
3. **Isolated execution.** Blocked on per-person execution phase 4 and
   questions 2 and 3. Use disposable accounts and synthetic secrets.
   **Exit:** `id` reports the member's account. The member can run a test in
   the shared checkout but cannot read a private owner fixture. A failed
   account switch runs no command. Restart and cleanup tests leave no
   reusable handles.
4. **Desktop pilot and documentation.** Blocked on steps 1–3. **Exit:**
   two signed-in teammates share a chat, only one can open Terminal, and
   revoking that person's grant closes every affected tab. Check a second
   device, a stale window, an older client and an owner terminal. Verify
   that no additional AWS sign-in is requested.

## Backward compatibility and rollback

Missing capability fields mean unavailable for teammates. Old clients retain
their existing behavior. A host that cannot understand the policy must
refuse teammate terminals. Before downgrade, disable grants, drain affected
sessions and verify cleanup. Leave chat membership and owner settings intact.

## Security considerations

A shell can run arbitrary programs under its OS account. Agent tool approvals
do not constrain a human shell. Shared writable files can affect other users
even when their terminals are separate. Use least-privilege workspace access
and require review before running a teammate's changes with higher privileges.
Host administrators retain their normal OS powers.

Audit grant, denial, open, reconnect, revocation and cleanup events with time,
actor, recipient, Crew, opaque session reference and outcome. Exclude commands,
output, working directories, environment variables and tokens. Apply existing
retention limits. Bound concurrent sessions per member and per host.

## Alternatives considered

- **Use the host account after a warning.** This would work on a single-user
  host but exposes its credentials and weakens isolation between members.
- **Use only a role right.** Two people with the same role would receive
  identical shell access. The owner needs to select just one of them.
- **Keep using Session Manager.** This remains useful for administrators
  but requires a separate login and host permissions outside Crew.

## Open questions

1. Should the per-person selection live alongside role assignments or in
   a separate owner-managed policy record? How should concurrent edits be
   presented to the owner?
2. Which hosts can reliably revoke access during a relay outage, and what
   maximum delay is acceptable between a remote removal and host enforcement?
3. Which platforms can isolate user processes and prove cleanup? Should
   the first pilot require a dedicated OS process container per session?
