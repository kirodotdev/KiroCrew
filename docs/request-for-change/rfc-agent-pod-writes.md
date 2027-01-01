---
title: An agent writes to the test pods this host's Dev Fleet pinned
summary: "Accepted 2026-12-22 by the repository owner's ruling, restated in [#57192](https://github.com/kirodotdev/KiroCrew/issues/57192). The core part is in the open pull request on branch `feat/pod-agent-write`: `ctx.pods.api` sends a write to a pod on this host pinned to the app's checkout only when it is one of `instance_pane_route_class.POD_WRITE_FIELDS` (send a message, open or retitle a chat, set the approval mode), matched on the literal path with only its listed body fields, behind the same pin, lock, per-request mint, credential-route refusal and audit row as a read. Dev Fleet's `pod_api` and the core re-pin follow."
status: in-progress
author: iamwhatever, with Kiro Crew
created: 2026-12-22
last-audited: 2026-12-22
audited-at: 5270253976e
doc-pr: 57198
implementation-prs: []
tracking-issues: [57192]
supersedes: []
superseded-by: []
---

# RFC: An agent writes to the test pods this host's Dev Fleet pinned

Status: accepted by the repository owner's ruling of 2026-12-22, restated in
[#57192](https://github.com/kirodotdev/KiroCrew/issues/57192). Nothing is built
yet. It replaces one bullet of the pod seam's design, the read-only rule
(`docs/system-specs/modules/app-kit-platform.md`, "Pod calls in the gateway",
*Reads only*), and nothing else of it.

## Summary

`ctx.pods.api` sends four writes as well as `GET` and `HEAD`, so Dev Fleet's agent
tool `pod_api` can drive a test pod's chats: send a message (`POST /api/chat`, which
opens a chat on a new slot key), retitle a chat (`PATCH /api/chat/slots/{slot}/title`),
set the approval mode (`POST /api/chat/mode`) and turn on YOLO for the whole pod
(`POST /api/chat/yolo-scope` with `gateway`). Every other write, a setting or a file
included, is refused (see Design). Approving the app's
`permissions.pods` at install is the owner's one consent; there is no other
switch and no click per write. Everything else about the seam stays: the pin,
the lock, the per-request mint in the gateway, the credential-route refusal, the
app redaction pass and the audit row.

## Motivation

A real-machine test of a Kiro Crew change runs in a pod. Most steps of such a
test are writes to the pod's own API: set the approval mode, open a chat, send a
prompt, answer a card. Today, measured at `5270253976e`:

- `pods_sdk.AppPodsSDK._api` refuses any method outside `READ_METHODS`
  (`"GET"`, `"HEAD"`) as `write_not_allowed`, before the lock, the mint and the
  send.
- The Dev Fleet app's `pod_api` tool schema lists `method` as `enum: [GET, HEAD]`,
  and its refusal text sends the agent to the owner:
  `kirocrew pod api <worktree> PATCH ... --allow-write` in their terminal.
- A sandboxed agent cannot mint a pod token itself: the pod's
  `/api/token/local` refuses a caller outside its gateway's namespaces
  (`member_owner_token_refused`), and the pod-e2e skill tells agents not to look
  for one and to hand config writes to the owner's terminal.

So every write is the owner's click or command. The owner is often away from the
machine, and the test stalls until they return.

The read-only rule was written because a write acts as the pod's owner over the
whole pod, and no route list bounds that. That is still true. What changed is the
owner's view of the trade: a Dev Fleet pod is a disposable test machine the owner
created for the agent's work, and an agent that cannot drive it cannot test.

## Goals

- An agent in a chat drives a pod this host runs from the checkout Dev Fleet
  names, with no owner action per write.
- The owner sees, where they trust Dev Fleet, that an agent can drive its pods.
- No new route, credential path or switch.

## Non-goals

- Pods on other hosts. The pods of
  [rfc-app-hosts-pods-owner-actions](rfc-app-hosts-pods-owner-actions.md) (3.3)
  stay read-only; this RFC changes only `ctx.pods`, which reaches pods on this
  host.
- Letting an agent hold a pod token. The token never leaves the gateway.
- Opening any credential route. Sign-in links, invites, secrets, token mints,
  terminals, cron jobs, and the definitions of MCP servers, hooks, agent specs and
  apps the pod would run stay refused, for writes as for reads.
- A per-route allowlist of "safe" writes.

## Design

**Amended in implementation: writes only drive the pod's chats.** Review of the
core change showed that a pod runs with its owner's real home, so a write outside
the credential set (`POST /api/file-write`, a skill, an import) lands on this
host's own agent specs, MCP registry and hooks, which the host then runs outside
any sandbox. The seam therefore sends a write only when
`instance_pane_route_class.POD_WRITE_FIELDS` lists it, matched on the literal path
sent, with the only body fields it may name: send a message (`message`, `slot`;
sent with `ws=1` and marked software-typed and agent-origin; to a new slot key it
opens the chat), retitle it (`title`), and set the approval mode
(`POST /api/chat/mode`: `mode`, `slot`; `normal`, `trust_reads`, `trust`, `yolo`),
and turn on YOLO for the whole pod (`POST /api/chat/yolo-scope`: `scope`, only
`gateway`).
Every other write, a config patch included, is
`write_not_allowed` and stays the owner's `kirocrew pod api --allow-write`. The
owner's examples (YOLO or Trust, a new chat, a message) are all on the list. The
"per-route allowlist" non-goal and the allowlist alternative below are replaced
by this paragraph; the list needs no pod router because it errs toward refusing.

### The seam (`apps/pods_sdk.py`)

- The method is still compared as an exact `str`; a write must then be one of the
  four routes in `POD_WRITE_FIELDS`, matched on its literal path with only its
  listed body fields, so every other write, a folded or padded spelling, `OPTIONS`,
  `TRACE` and `CONNECT` are refused as `write_not_allowed` before anything is sent.
- A read still carries no body and still reaches the pod as `GET`. A write is
  sent as named; its `body` is JSON text or `None`, sent as the JSON body. A body
  that is not a `str` is `invalid_argument`.
- Every write takes the same refusal a read takes:
  `instance_pane_route_class.is_credential_route(method, path)` and
  `is_owner_only_read`, matched for the write's own method. That set already
  lists the writes that mint, return or manage a credential and the writes that
  define a process the pod would run outside its tool gate (MCP servers, hooks,
  agent specs, plugins, cron jobs, app installs, runtime installs, the terminal).
- Then, unchanged: the grant read before and under the pod's lock, the pin
  compared under the lock (`read_json.pin_refusal`), the per-request mint and
  send over the pod's private socket inside one 60-second hold
  (`runtime_client.pod_api`, now with `allow_write=True` for a write), the token
  scrubbed from the answer, the app redaction pass, and one Security Event Log
  row per call with the method, the path without its query and the status.

### The consent

`permissions.pods` stays one flag grant. Its three owner-facing texts say what it
now allows:

- the trust prompt's `trust-pods` box (`pods_desc`);
- the CLI install summary's `Pods:` line (`apps/permissions.py`);
- the held-back line for an update that adds it (`grants_reconsent_pods`).

Each says the app reads a running pod's API and writes to its chats as the owner,
so an agent can drive them (YOLO, chats, messages) with no click, only for a pod
on this computer running the checkout the app names.

An install that approved `permissions.pods` before this change keeps its
approval. The grant's reach widens with no new prompt; that is the owner's
ruling ("installing and trusting Dev Fleet is the consent").

### Dev Fleet (its own repository)

- `pod_api` takes a write method and an optional `body` (JSON text); the gateway
  decides which writes go. Its
  description says the agent drives the pod itself and must not ask the owner to
  click.
- The pod-e2e skill says the same, and stops telling agents to hand writes to
  the owner.
- Core's `adoption-pins.json` is re-pinned to the Dev Fleet release that ships
  it, as for any Dev Fleet release.

## Migration plan

1. **This RFC** (docs only). Exit: merged with a maintainer's approval.
2. **Core** (`ctx.pods` writes and the three consent texts, spec and skill text).
   Exit: `test/test_app_pods_sdk.py` shows a write reaching a pinned pod with its
   method and body, a write to a pod pinned elsewhere refused with nothing sent,
   every listed credential route refused for its own method, and every unsent
   method refused before the lock.
3. **Dev Fleet** `pod_api` and pod-e2e, then the core re-pin. Exit: a real pod
   driven from an agent chat (YOLO on, chat created, message sent) with no owner
   action. An older core refuses the write as before (`write_not_allowed`), so
   the app may ship first.

## Backward compatibility

`ctx.pods.api`'s signature does not change; it already took `body`. An app that
sent only reads sees no change. An older core given a write still refuses it, so
a newer Dev Fleet degrades to today's behaviour.

## Security considerations

- **What a write can do.** A write acts as the pod's owner, but only the four
  listed writes go: a message, a chat title, the approval mode and whole-pod YOLO.
  The pod's config, safety switches, skills and files stay the owner's. The
  residual the owner accepted: with YOLO or Trust on, the pod's chats run tools
  with no approval, inside the pod's own sandbox.
- **What stays closed.** Every route `is_credential_route` names, for every
  method; every owner-only read; a pod that is not pinned to the checkout the app
  names; a pod on another host. The credential is minted per request in the
  gateway and scrubbed from the answer.
- **Who can call it.** Only an app that declares `permissions.pods`, whose owner
  approved it and enabled the app; the grant is read again under the pod's lock.
- **Audit.** One row per call, as today, now with write methods.

## Alternatives considered

- **A default-off Feature preview or a second grant.** Rejected by the owner: one
  consent at trust time, not two.
- **An allowlist of chat-only writes** (the relayed pane's write scopes plus the
  approval-mode routes). Narrower, but it needs a strict matcher the gateway can
  only build from the pod's router, which the gateway does not hold for a pod of
  another checkout, and every test that needs a setting would stall again.
- **Hand the agent a pod token.** Rejected: the token would outlive the call and
  reach the agent's shell and transcript.

## Open questions

None blocking. A maintainer may later narrow writes on `strict`-tier hosts; that
would be a new RFC.
