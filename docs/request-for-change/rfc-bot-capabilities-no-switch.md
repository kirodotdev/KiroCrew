---
title: Every Bot can ask for its worker's capabilities, with no per-Bot switch
summary: "Accepted 2026-12-12 by maintainer bolichen97 in [the sign-off on #51442](https://github.com/kirodotdev/KiroCrew/pull/51442#issuecomment-7656732104). Shipped in [#51344](https://github.com/kirodotdev/KiroCrew/pull/51344); verified at `cce2f5f390` with it applied: `crewmate_dynamic_capabilities.py`, `enabled_for` and `continue_after_opt_in` are gone. Records the owner decision of 2026-12-11 that #51344 implements: the per-Bot `dynamic_capabilities` preview switch, its Profile row and the Preview opt-in card go, and every Bot can ask for its worker's capabilities on a `crewmate.capabilities` card that still needs the owner's press. Before it, at `e2be22e558`, the switch was `enabled_for` in `crewmate_dynamic_capabilities.py`, and its opt-in card held the request until Turn on (`continue_after_opt_in` in `dashboard/handlers/member_self.py`). Amends `rfc-bot-hears-user-card-answers.md`, `rfc-bot-workers-conduct.md` and `rfc-conductor-worker-profiles.md`. Answers [#51303](https://github.com/kirodotdev/KiroCrew/issues/51303)."
status: implemented
author: kirocrew agent session, directed by the repository owner
created: 2026-12-11
last-audited: 2026-12-12
audited-at: cce2f5f390
doc-pr: 51442
implementation-prs: [51344]
tracking-issues: [51303]
supersedes: []
superseded-by: []
---

# RFC: Every Bot can ask for its worker's capabilities, with no per-Bot switch

**Status:** `implemented`. Accepted 2026-12-12 by maintainer bolichen97 in
[the sign-off on #51442](https://github.com/kirodotdev/KiroCrew/pull/51442#issuecomment-7656732104),
as written, including the accepted risk in its threat section. The repository
owner decided this on 2026-12-11 (owner decision 2026-12-11).
[#51344](https://github.com/kirodotdev/KiroCrew/pull/51344) builds all of it;
this document landed on its own, in #51442, because #51344 removes a preview
gate and reverses what three
RFCs here describe (one `implemented`, one `partial`, one `draft`), and the First Principles lane reads that decision from
the base. Code read at main `cce2f5f390` with #51344 applied:
`crewmate_dynamic_capabilities.py`, `enabled_for` and `continue_after_opt_in`
are gone. The sections below were read
on main at `e2be22e558` and on the head of #51344 at `128b1d529a`.

## 1. Problem

A Bot whose worker lacks a skill or an MCP server can find one
(`find_capabilities`) and ask for it on a card (`request_capabilities`). On
main it may do so only after the owner turns on a per-Bot preview switch,
`agents.<name>.dynamic_capabilities`, default off
(`src/kiro_crew/crewmate_dynamic_capabilities.py`, `enabled_for`). With the
switch off:

- `find_capabilities` answers only a short read;
- the first `request_capabilities` raises a Preview opt-in card (Turn on / Not
  now) instead of the capability card, and holds the request until Turn on
  (`continue_after_opt_in` in
  `src/kiro_crew/dashboard/handlers/member_self.py`);
- a `crewmate.capabilities` card the Bot proposes through `propose_change` is
  refused `dynamic_capabilities_off`;
- the Bot's prompt and its worker-gap wake name no `find_capabilities` and
  send it straight to `request_capabilities`, whose first call raises the
  opt-in card (the `_manual` texts in `src/kiro_crew/crewmate_prompts.json`).

So a person had to find a Preview row on each Bot's Profile, or press an extra
opt-in card for each Bot, before that Bot could even ask for what its worker
was missing.

## 2. Decision

Owner decision 2026-12-11:

- The per-Bot switch is removed: the `dynamic_capabilities` field, its Profile
  row, the Preview opt-in card, the `_manual` prompt texts and the test seam.
- Every Bot behaves as a Bot with the switch on does on main: the full
  `find_capabilities`, the capability card at the first `request_capabilities`,
  the capability summary in the hand-off, the `[Capabilities added]` nudge and
  the full prompt texts.
- A `config.json` that still carries the key loads; the key is kept as an
  unmodelled record key and never read. `PUT /api/agents/{name}` ignores the
  field. Every opt-in card from an older build, pending or finished, fails
  re-validation and is dropped at load with its history (`rebuild_record` in
  `src/kiro_crew/dashboard/change_cards_records.py`).

## 3. What still guards the path

None of these reads the removed switch, and #51344 changes none of them.

| Guard | Where (head of #51344) | What it stops |
|---|---|---|
| User-turn rule | `_USER_TURN_OPERATIONS` (`cards.propose`, `member.propose_self`) in `src/kiro_crew/dashboard/handlers/guide.py`; `not_user_turn` in `src/kiro_crew/dashboard/handlers/member_self.py` | A turn the person did not send cannot raise the card. The one exception is `request_capabilities` in the Bot's own thread, on a check-in or worker-report wake, with a draft of gateway servers only (`_gateway_servers_only` in `member_self.py`); channel and scheduled turns get none |
| `origins_not_accepted` | `api_cards_agent_propose` in `src/kiro_crew/dashboard/handlers/change_cards.py` | A caller cannot supply its own gateway `origins` for a server |
| Install policy | `extension_install_denied` in `src/kiro_crew/extension_governance.py`, read in `registry_install_plan` (`src/kiro_crew/dashboard/handlers/mcp_discover.py`, on an LTS edition, refused `blocked_by_policy`) and `resolve_server` in `src/kiro_crew/dashboard/handlers/member_capability_catalog.py` | On an LTS edition, a registry server the operator's policy forbids is refused; a gateway server must be one this gateway runs and has switched on, with no credential in its arguments (`_carries_settings`) |
| Governance ceiling | `sanitize_agent_config_governance` in `put` (`src/kiro_crew/mate_capabilities.py`); `approval_withheld_by_policy` in `src/kiro_crew/dashboard/change_cards_readers.py` | Governed `allowedTools` entries and a governed server's `autoApprove` are stripped from the written file; a card whose every approval is stripped is refused |
| The owner's press | the card's one step, `PUT /api/agents/{name}/capabilities`, behind `require_owner_dashboard_request` in `api_member_capabilities` (`src/kiro_crew/dashboard/handlers/agent_capabilities.py`) | Nothing is written until the owner presses the `crewmate.capabilities` card in the browser. Approval modes (YOLO, Trust all tools) approve the tool call that raises the card, never the card |

At the worker's session start the organisation's MCP registry still applies; a
server it drops does not start (`registry_dropped` in
`src/kiro_crew/acp/mcp_session_report.py`).

## 4. What changes for a draft the Bot wrote itself

A Bot can also raise this card through `propose_change` with a draft of raw
operations it wrote, including an MCP server entry with a launch line of its
choice. That path does not run `resolve_server`, so the install policy and the
credential check of section 3 do not run on it; the user-turn rule, the
governance ceiling and the owner's press do.

This is not new power. On main the same path is open to a Bot whose switch is
on, to the main assistant for any Bot with no switch, and to any chat through
an MCP-page card with a hand-written entry (`request_server` with
`source: custom`). #51344 grows who holds it from "the main assistant and
switched-on Bots" to "every Bot". The card shows the whole entry, launch line
included, before the owner presses it. Closing that gap for every caller is a
separate change and is not decided here.

## 5. Cost, measured

Prompt size, from the real builders (`build_member_section` in
`src/kiro_crew/context_assembly/member.py`; `report_prompt` in
`src/kiro_crew/dashboard/mate_thread_wakes.py` with a reply that starts
`MISSING CAPABILITY:`), at 4 characters per token as
`_PROTECTED_CONTEXT_CHARS_PER_TOKEN` in
`src/kiro_crew/context_assembly/budget.py` counts. Command: a pytest probe that
calls both builders for a Bot named `Atlas` with mate tools bound, with the
switch's `_override` set off and on on main and with no switch on the head, run
as `pytest -o addopts="" -s test/test_probe_size.py` in each tree. The probe is
not committed; its code is in #51344's description.

| Text | main `e2be22e558`, switch off | main, switch on | head `128b1d529a` |
|---|---|---|---|
| A Bot's prompt section | 13,493 chars / 3,373 tokens | 13,568 / 3,392 | 13,570 / 3,392 |
| A worker-gap wake | 1,319 / 329 | 1,473 / 368 | 1,473 / 368 |

A Bot that had the switch off carries about 19 more tokens in each turn's
section and 39 more in a wake that reports a gap. A Bot that had it on carries
2 more characters in its section (the same 3,392 tokens; the same count on the
head merged with `e2be22e558`) and the same wake.

Steps from "my Bot's worker lacks X" to "X is installed", counted from the code
paths above, not timed on a live gateway:

| | Bot tool calls | Presses by the person |
|---|---|---|
| main, switch off, first request | 2 (`find_capabilities`, `request_capabilities`) | 2 (Turn on, then the capability card) |
| main, switch on, or after Turn on | 2 | 1 |
| head | 2 | 1 |

The first row's opt-in card was seen on this host by an in-process probe of
`POST /api/member/self/propose` (the real-machine section of #51344).

## 6. Amends

#51344 adds a dated amendment to each of:

- `rfc-bot-hears-user-card-answers.md`: there is no tool-access card any more.
- `rfc-bot-workers-conduct.md`: the `dynamic_capabilities` precedent it models
  `worker_conducts` on is gone; `worker_conducts` keeps its shape.
- `rfc-conductor-worker-profiles.md`: Bot dynamic capabilities has no switch.

## 7. Alternatives considered

- **Keep the switch, off by default** (main). Rejected: every Bot needs an extra
  press before it can ask, and the capability card already needs the owner's
  press, so the opt-in adds a step and no protection the card lacks.
- **Keep the switch, default it on.** Rejected: it keeps a field, a Profile row,
  a second prompt text and an opt-in card that almost nobody would use, and an
  old config's stored `false` would still silently stop that Bot.
- **One gateway-wide switch instead of one per Bot.** Rejected for the same
  reason as the first: the owner's press already gates every grant, so a
  second gate adds a step and no protection.
- **An operator policy term to turn Bot-driven requests off.** Not added: the
  install policy and the governance ceiling already bound what a pressed card
  can install and approve, and an organisation that needs more can propose
  that term in its own RFC.

## 8. How to undo

A `git revert` of #51344 brings the switch, its row and its card back. A
config that still carries the key keeps it on round-trip, so each Bot gets its
old value back; a Bot created in between has none and starts off.
Capabilities the owner granted in between stay in the Bot's worker file; remove
them in the Bot's settings. Opt-in cards dropped in between, Not now answers
included, are not restored, so such a Bot may ask again. The same change sets
this RFC to `withdrawn`.

## 9. Not decided here

- A request path for a plain conductor chat (not a Bot); the switch never
  applied to it.
- Running the install-policy and credential checks on hand-written capability
  drafts for every caller (section 4).
