---
title: The owner's yes on a dashboard card writes the Dev Fleet grant an older install never got
summary: "Nothing built on main; acceptance requested from a maintainer. Verified at `1cc29c6434`: `grant_host_exec` (`src/kiro_crew/apps/host_exec_grants.py`) is called only from `enable_app` and `register_external_app`, and an install enabled before #30816 gets `app_not_enabled` from every agent pod tool (`agent_pod_api.enabled_refusal`). Proposes a third writer: a person-only approval card in the calling chat whose grant is written only when the card's shared-decision responder is the owner (`is_owner_principal`)."
status: draft
author: iamwhatever
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 1cc29c6434
doc-pr: 49163
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: The owner's yes on a dashboard card writes the Dev Fleet grant an older install never got

## The problem

[#30816](https://github.com/kirodotdev/KiroCrew/pull/30816) moved the pod gate's
authority from `apps/dev-fleet/installed.json` to a marker under
`host-exec-grants/`. `installed.json` sits in an agent-writable, renamable
directory, so a sandboxed shell could forge `enabled: true` and start a pod outside
the sandbox. The marker sits in a sealed top-level directory, and only the gateway
writes it, on an owner enable (`enable_app`) or an owner registration
(`register_external_app`).

An install that turned Dev Fleet on before #30816 has `enabled: true` in the record
and no marker. Every agent pod tool (`pod_up`, `pod_status`, ...) is then refused
`app_not_enabled`, and the only fix is a hint in brackets at the end of the refusal:
turn the app off and on again in the App Store. The agent reads that hint; the
owner usually never sees it.

## The decision

When an agent's pod tool call finds no grant while the record says Dev Fleet is on,
the gateway raises one approval card in the calling chat:

> An agent asks to start Dev Fleet pods on this machine. Pods run code outside the
> sandbox. Dev Fleet shows as on but holds no grant, which happens when it was turned
> on before a security update. Allow agents to start pods?

The card states only what the gateway measured. The record is agent-writable, so the
card never claims the owner turned the app on, and its detail line says to reject if
they never did.

The owner's Allow writes the grant (`grant_host_exec`) and the call goes on. A
reject, no answer, or any answer that is not the owner's own leaves today's
refusal, whose first sentence now says what to do.

This adds a third writer of the grant. It does not change who the grant's
authority is: the owner, by an action an agent cannot take.

## Why it is safe

The record is the reason to ask, never the authority. A forged record raises the
card at most; nothing is written unless the owner says yes.

The card is an existing state-level approval
(`DashboardState.request_approval`, `person_only=True`), so it inherits these
existing properties:

| Answer path | Writes the grant? | Why |
|---|---|---|
| Owner clicks Allow on the dashboard | yes | the decide route records the owner as the responder |
| Trust or YOLO sweep | no | a sweep skips `person_only` records |
| An app token (`sessionApproval`) | no | an app never resolves a state-level approval (`_resolve_app_approval`) |
| An agent or MCP process (internal secret) | no | its responder is the system principal (`derive_principal`), never the owner |
| A bare resolve (channel button, bulk path) | no | no verified responder is recorded |
| A Shared Crew teammate | no | the responder is not the owner (`is_owner_principal`) |
| Expiry, cancel, gateway restart | no | the wait ends with no decision |

The new rule on top of those: after the card settles as approved, the gateway reads
its shared-decision record (`decisions_for(state)`) and writes the grant only when
the responder is the owner (`shared_crew.owner.is_owner_principal`). It then reads
the record again, so a disable that landed while the card was open wins.

Nothing here is reachable from an always-allow rule, an approval mode, a config
value, or any file an agent can write. No check from #30816 or #44830 (checkout
trust, `dev_fleet.repo_path`) changes: the grant only passes the enable gate, and
`pod_trust.start_refusal` still runs on every start.

## No prompt spam

- One card is open at a time for this grant (one gateway-held task).
- A person's no is kept in memory until the gateway restarts; no second card
  follows it. The App Store toggle stays the way back.
- An unanswered card ends after the dashboard's usual approval window; a later
  call may ask again.

## The tool call waits a short time

Pod tools declare short timeouts (30s to 210s). The call waits at most 20s for the
answer. If the owner has not answered yet, the call is refused with "The owner was
asked on the dashboard to allow Dev Fleet pods on this machine. Call this tool again
after they allow it." The card stays open, and a later call after the owner's yes
finds the grant.

## What does not change

- A fresh enable writes the grant in `enable_app`, as today; the card never shows.
- An install with Dev Fleet off gets today's refusal; the card never shows.
- The owner's own buttons on the Dev Fleet page go through the app backend and the
  owner-only gateway routes; they never raise the card.
- No persisted format, config key or API changes. A `git revert` removes the card
  and the grants it wrote stay valid, the same as grants an enable wrote.

## Alternatives not taken

- Backfill the grant from `installed.json` at start-up: reopens the hole #30816
  closed.
- Keep the hint only: the owner rarely sees text an agent reads.
- A new card type with its own owner-only decide route (as the deny-rule override
  has): more code for the same guarantee the responder check already gives.

## Build

One code PR: `apps/builtins/dev_fleet/grant_card.py`, one call in
`agent_tools.handle_agent_tool`, the refusal text in `agent_pod_api.enabled_refusal`,
the writer list in `apps/host_exec_grants.py` and `docs/system-specs/modules/dev-fleet.md`,
and `test/test_dev_fleet_grant_card.py`. No file in it is on the Sensitive Change
Review list.
