---
title: Restrict a managed browser task to approved origins
status: draft
author: takashi-uchida (drafted with Codex)
created: 2026-12-16
last-audited: 2026-12-16
audited-at: 5b9f7aa211
doc-pr: null
implementation-prs: []
tracking-issues: [50694]
supersedes: []
superseded-by: []
---
# RFC: Restrict a managed browser task to approved origins

Draft · 16 December 2026 · [Issue #50694](https://github.com/kirodotdev/KiroCrew/issues/50694)

## Summary

A developer asks Crew to reproduce a checkout error on a development site.
The site links to a production console where the developer is already signed
in. The developer wants two guarantees. The browser starts without that
login, and following the link sends no request to the production console.

**Decision requested.** Approve a feasibility study for an opt-in task with
a fresh managed browser and an exact list of permitted HTTPS origins. Block
out-of-scope requests before sending them. To expand the list, require the
user to start a new task. Keep the feature unavailable until the study
demonstrates that enforcement covers the supported browser traffic.

## Motivation and current behavior

The [maintainer response](https://github.com/kirodotdev/KiroCrew/issues/50694#issuecomment-7587735586)
identifies two useful controls already available. Kiro's Chromium separates
personal browser state. Per-chat isolation separates chats. Neither choice
tells Crew which destinations this particular task should reach.

Source review at [5b9f7aa211](https://github.com/kirodotdev/KiroCrew/tree/5b9f7aa211678c168ca1046b2fed1b9b2993e3d3):

- In [browser_ops.py](../../src/kiro_crew/dashboard/handlers/browser_ops.py),
  `run_browser_op` checks browsing policy and `_bind_target` consults
  [session_contexts.per_session](../../src/kiro_crew/browser_harness/session_contexts.py).
  `_own_targets` filters targets by context. A chat can outlive a task.
- `build_context` supplies `check_listed_host` and `listed_landing_inward`.
  In [ops.py](../../src/kiro_crew/browser_harness/ops.py), `refuse_before_open`
  and `_refuse_committed_url` use `url_passes`. A check after a page commits
  is too late to prevent a request. Keep the existing checks and add a
  separate restriction that can only narrow access.

## Goals and limits

- Let a user review a short list before the first browser action and see
  which scope is active during agent work and manual takeover.
- Keep the policy effective across redirects, new tabs and background requests.
- Preserve existing tool approvals and administrator restrictions.

This controls destinations for the managed browser. It cannot distinguish
development from production behind the same origin, prevent an approved
server from forwarding a request, or constrain other tools such as a shell.
Teams with a shared console origin need separate accounts and resource
permissions. Per-path rules, HTTP method rules and a general agent sandbox
are outside the first release.

## Design

### A task the user can see

In the chat, the user chooses **Start restricted browser task**, enters a
label and approves the displayed origins. A task spans browser calls until
the user ends it, the chat ends, or its runtime is lost. It has one owner
and one fresh context. Permit only one active task per chat. Other members
cannot drive it or change its scope. If the caller cannot be distinguished
from the owner, refuse to start in that chat.

Example of the confirmation screen, using reserved example names:

> **Restricted browser · Development**\
> Allowed sites\
> `https://dev.example.test`\
> `https://api.dev.example.test`\
> Every path on both sites will be reachable. Only use accounts that have
> development access.\
> **Start task** · **Cancel**

Keep the label, current origin and list accessible in trusted browser-panel
controls outside page content. The label is supplied by the user. Crew
does not certify that the environment is safe. Give the state a text label
and announce changes to screen readers.

### Rules and ownership

1. Accept one or more HTTPS origins. Display the canonical scheme, ASCII
   hostname and non-default port before confirmation. Use the browser's
   URL semantics, normalize the default port and compare exact origin tuples.
   Reject credentials, wildcards, ambiguous hosts, trailing dots, IP literals,
   non-root paths, queries and fragments in policy entries. Do not silently
   broaden a pasted URL into a site-wide grant.
2. Bind the immutable set to the authenticated principal, chat, server-issued
   task ID and browser context. The gateway resolves this binding for every
   call. Model arguments, page content and imported recipes cannot supply
   grants. Recheck current governance on use. Any denial wins.
3. Start a dedicated managed Chromium process with an ephemeral profile.
   Exclude personal profiles, saved credentials, automatic sign-in helpers
   and existing tabs. No fallback to the regular browser. An empty initial
   page can exist before navigation. Disallow external protocol launches,
   user-supplied non-HTTPS navigations and downloads in the initial release.
4. On end or loss of control, stop input and network access first, terminate
   the process, dispose of storage and invalidate all handles. Keep a visible
   **Task ended** state. Require explicit user action before resuming
   unrestricted browsing in that chat. Never retry pending calls there.

### Enforce before dispatch

Use two checks. The gateway can explain a refused destination before an
explicit open. The managed runtime must independently mediate outbound
requests before any application data leaves, even without a tool call.
The study should compare a browser network-service policy with a dedicated
egress boundary that forces all browser traffic through it. A transport
filter alone is insufficient if it cannot identify the effective origin
of each request on a reused connection.

Install enforcement before creating the first navigable target. Cover each
redirect hop, frame, popup, subresource, form submission, fetch, beacon,
worker and speculative load. Block unsupported network channels, including
WebSockets and WebRTC, in the first release. If a channel cannot be mediated
or disabled, the runtime is unsupported. A lost controller must leave the
network guard closed. Never transfer a tab to an unguarded context.

| Attempt | Expected outcome |
|---|---|
| Open an approved site and follow a same-origin link | Continue if all existing checks allow it |
| Approved site redirects to an unlisted sign-in site | Stop before the next hop and show the blocked origin |
| A page submits a form to an unlisted site | Block the submission and discard the body |
| An unlisted image loads in the background | Block, aggregate repeated notices and leave the approved page usable |
| An approved site changes tenant using a path | Origin policy permits it. Resource authorization must protect the tenant |
| The browser crashes or the binding goes stale | End the task. Reject queued actions and require a fresh confirmation |

### Recovery and audit

Show **Blocked by task scope**, the destination origin and **Review sites**.
Only the user can open a replacement task with a reviewed set. Do not
replay a blocked operation, including a POST, when access changes. Keep
background denials out of approval dialogs to avoid repeated prompts.

Record start, denial and end with an opaque task ID, actor, time, operation
class and reason. Keep raw URLs, credentials, query strings, request bodies
and page contents out of these records. Show a blocked origin only to the
authorized user. Apply existing retention and access rules.

## Migration plan

Each phase is a separate PR. Stop after any phase without changing the
behavior of ordinary chats.

1. **Feasibility report.** Use local test origins with independent server
   counters and synthetic accounts. Exercise every channel above, concurrent
   tasks, process loss and takeover. Record the supported platform matrix,
   any gaps and a go/no-go verdict in this RFC in the same PR.
   **Exit:** the approved control receives its request, the disallowed
   server receives zero requests, and no task sees a seeded personal or
   sibling cookie. Any unresolved case blocks phase 3.
2. **Policy model and fixtures.** After agreement on question 1, add a
   standalone matcher and lifecycle tests without exposing a user control.
   **Exit:** table tests cover ports, Unicode normalization, invalid syntax,
   sibling hosts and expired handles. No denied governance case becomes allowed.
3. **Guarded runtime.** Blocked on a positive phase 1 verdict, phase 2 and
   question 2. Add the guarded process behind a disabled capability.
   **Exit:** repeat the counter tests with the actual harness, including
   loss of the gateway during a pending request. No unguarded fallback occurs.
4. **Opt-in UI and documentation.** Blocked on phase 3. Ship the confirmation,
   status, refusal and teardown flow together. **Exit:** two test users cannot
   operate each other's task. Changing scope creates fresh storage and sends
   no pending request. Existing browser and takeover tests still pass.

## Backward compatibility and rollback

Leave saved browser preferences unchanged. Older clients cannot drive a
restricted task. If support is withdrawn, terminate active restricted tasks
before disabling the capability. The user can then explicitly choose an
ordinary chat workflow.

## Security considerations

The main risk is a false promise of isolation. Keep the control unavailable
where the runtime cannot enforce it. Show every approved origin because
dependencies and identity providers also receive data. A malicious approved
site can act within its own authority. Existing confirmation requirements
for consequential actions remain in force.

## Alternatives considered

- **Isolated profile alone.** Useful today, but a freshly authenticated
  development session can still follow a production link.
- **Warn after navigation.** The server may already have accepted a write.
- **Allow once and resume.** Replaying a form or a queued agent action can
  cause an unintended change. A new task makes the next action explicit.

## Open questions

1. Is exact HTTPS origin scope with a fresh task on every change sufficient
   for the first release, especially for teams using federated login?
2. Which platforms can enforce this invariant through controller failure,
   and who owns the browser runtime support matrix?
