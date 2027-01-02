---
title: A cron tab that hits a cron-profile refusal offers a Fork button
summary: "Accepted 2026-12-18 by maintainer bolichen97 in [the approval of #49672](https://github.com/kirodotdev/KiroCrew/pull/49672#pullrequestreview-6408914406). Answers item 4 of [#33992](https://github.com/kirodotdev/KiroCrew/issues/33992). Phase 1 is built: a person's composer reply in a cron tab that the cron surface profile refuses shows a fixed hint with a Fork button on the refused call (`cron_fork_offer.py`, `CronForkHint.tsx`); the refusal and the cron profile are unchanged."
status: implemented
author: smeyffret, with kirocrew
created: 2026-12-08
last-audited: 2026-12-21
audited-at: 9676e25e71
doc-pr: 49672
implementation-prs: []
tracking-issues: [33992]
supersedes: []
superseded-by: []
---

# RFC: A cron tab that hits a cron-profile refusal offers a Fork button

Status: implemented. Accepted 2026-12-18 by maintainer bolichen97 in
[the approval of #49672](https://github.com/kirodotdev/KiroCrew/pull/49672#pullrequestreview-6408914406).
It answers the narrow part of [#33992](https://github.com/kirodotdev/KiroCrew/issues/33992)
(item 4: "when a write is blocked in a cron thread, offer a way out"). Phase 1 below is built.
Code references were read on main at `f8e25d96e1`.

## Summary

When a person replies in a cron job's chat tab and the agent's tool call is refused by
the cron governance profile, the dashboard shows one hint under the refused call:
"This scheduled job's chat has limited permissions. A new chat uses your usual ones."
with a **Continue in new chat** button. The
button runs the existing fork. The cron profile does not change, and no new chat type
is added.

## Motivation

### Current state on main

- A cron tab is the slot `cron-<job id>`, linked to the session key `cron:<job id>`
  (`api_cron_to_chat` in `src/kiro_crew/dashboard/handlers/cron_runs.py`). Every turn in it,
  including a reply a person types, runs under that key.
- The key classifies to the `cron` surface (`_infer_source` in `src/kiro_crew/sel.py`), and `cron` is
  an unattended surface (`_UNATTENDED_SURFACES` in
  `src/kiro_crew/platform/governance_profiles.py`). So the cron profile governs the
  person's reply too. The evaluator
  (`src/kiro_crew/platform/governance_parts/evaluator.py`) returns a `Decision`
  whose `layer` is `profile` for a profile refusal and `policy` for a ceiling
  refusal; its reason reads `profile denies: <reason>` or `policy denies: <reason>`.
  `_governance_denial` (`src/kiro_crew/hook_runtime/governance_gate.py`) keeps only
  the reason, wrapped as `Blocked by governance policy: <reason>`. The gate
  (`src/kiro_crew/hook_runtime/gate_tiers.py`) passes that string to
  `ToolHookResult.deny_policy` (`src/kiro_crew/hook_runtime/hook_types.py`), so the
  refusal is a policy deny, not a security deny, and `ToolHookResult` carries the
  reason string but not the layer.
- The deny-override card cannot lift such a refusal: it drops every governance-pinned
  key (`HookManager.judge` in `src/kiro_crew/hook_runtime/hook_manager.py`). That is correct, and this RFC
  keeps it.
- A fork already gives the way out. `fork_slot` builds the child with
  `get_or_create_slot` (`src/kiro_crew/dashboard/chat_fork.py`) and does not copy
  `linked_session_key`, so the child runs as `dashboard:<slot>`.

### Evidence: fork test on main

Run on main at `1346d63d43` in an isolated pod (2026-12-08), with the live gateway
untouched:

1. Created an agent cron job and ran it. Its file write was refused; its tab ran under
   `cron:6f2ca5a7`.
2. `POST /api/chat/slots/cron-6f2ca5a7/fork` returned a child with both messages of the
   cron run and no `linked_session_key`. Its transcript file is
   `dashboard_<child>.jsonl`.
3. A turn in the child answered from the cron run's context.
4. `kirocrew policy explain tools fs_write`, against the host's real policy, reports
   `active profile : cron` for the key `cron:6f2ca5a7` and `(none — policy only)` for
   the key `dashboard:<child>`.

### The problem

The fork works, but nothing points to it. The person sees a refusal they cannot act
on, and the usual reaction is to open a new chat and paste the context by hand
(#33992, item 2).

## Goals

- A person who hits a cron-profile refusal in a cron tab sees one way out, at the
  refusal, in one click.
- The way out keeps the cron run's context.
- The cron profile, and every unattended cron run, behave exactly as today.

## Non-goals

- No one-time grant, and no change to any profile or to the deny-override card.
- No new "tuning chat" type, no Schedule-page links, no sidebar placement change
  (#33992 items 1 to 3 stay open there).
- No hint for scheduled runs: nobody is watching them.

## Design

1. **Trigger.** In the dashboard deny branch
   (the `TOOL_DENY` branch of `_decide_permission_request` in
   `src/kiro_crew/dashboard/chat_turn/tool_approval.py`), when all hold:
   - the slot's `linked_session_key` starts with `cron:`;
   - the verdict is a policy deny (`security_deny` is false) whose governance
     decision has `layer == "profile"`. The trigger reads this field, not the
     reason text. `_governance_denial` returns only a reason string today, and
     `_tier_governance` (`src/kiro_crew/hook_runtime/gate_tiers.py`) builds the
     `ToolHookResult` from it. Phase 1 has `_governance_denial` return the decision
     with its reason, as `PolicyRefusal` already does for script hooks, and
     `_tier_governance` puts the decision's layer on the `ToolHookResult`. A deny
     that carries no layer (for example a spawn-policy deny, whose string drops it)
     shows no hint;
   - the refusing profile came from the cron surface binding. `resolve_active_scope`
     (`src/kiro_crew/platform/governance_profiles.py`) picks an agent's task binding
     before the surface binding, and both give `layer == "profile"`. A fork keeps the
     agent, so a task-bound refusal would refuse again in the child. Phase 1 carries
     the binding kind that selected the profile next to the layer, from the decision
     to the `ToolHookResult`, and a refusal from any other binding, or with no
     binding kind, shows no hint;
   - the turn was typed by a person in the composer, not sent by a Dashboard card, an
     app or a cron script: `turn._from_composer and not turn._card_origin`.
     `_from_composer` alone excludes apps, agent-origin sends and cron scripts, but
     not card sends;
   - no hint was shown yet in this turn.

   `_api_chat_send` (`src/kiro_crew/dashboard/chat_api/chat_send.py`) computes
   `_from_composer` as a local value today. Phase 1 carries it onto the turn, and
   through the queue on a send that waits for a busy tab: the drain reads the
   composer-send mark of its live entries, which a restored entry does not keep.
   `_card_origin` is already on the turn: `_api_chat_send` sets it for a card send,
   and `_decide_permission_request` already reads it.

   A scheduled run never reaches this branch: it runs through
   `src/kiro_crew/slack/gateway_runtime/cron_turn.py`, not the dashboard chat turn.

   The branch then attaches a `fork_offer` to the refused call's pill. It changes
   nothing else: the call is refused exactly as today.
2. **Display.** The pill shows the hint sentence and a **Continue in new chat** button.
   The button runs the existing fork-and-open flow, `useForkSession`
   (`website/src/pages/useChatPageSlotSwitches.ts`), for the cron tab from the head.
   That flow captures the fork origin, dispatches `forkSlot`, and, when `forkMayOpen`
   allows it, switches to the child and opens its sidebar folder. `forkSlot` alone
   only creates the child; it does not open it. When the refused call sits in the
   turn's step fold, the hint shows under the step toggle instead, folded or open,
   so it is never drawn inside the dimmed steps and one hint is always in view.
3. **Once per turn.** A turn with several refused calls shows one hint, on the first.
4. **No data in the hint.** The hint is fixed text. It does not echo the refusal
   reason, which the pill already shows.

A cron-profile refusal does not reach a person's turn through the KAS harness's own
permission layer. The KAS spec projection drops every `allowedTools` grant a profile
of the session governs (`_ceiling_permitted` in `src/kiro_crew/acp/kas_agents.py`,
asked through `may_skip_gate_for_session` in `src/kiro_crew/platform/governance.py`),
so such a call keeps prompting, and its permission request reaches the deny branch
above.

## Migration plan

**Phase 1** (one PR): the trigger, the pill hint and the button.

Exit criteria:

- A unit test: a cron-linked slot, a person-sent turn and a policy deny whose
  decision layer is `profile` from the cron surface binding produce one `fork_offer`;
  a security deny, a deny whose layer is `policy`, a deny with no layer, a profile
  deny from an agent's task binding, a `dashboard:` slot, a Dashboard card send or a
  scheduled run produce none.
- A unit test: `_tier_governance` puts the decision's layer and binding kind on the
  `ToolHookResult` for a profile refusal and for a policy refusal.
- A frontend test: the button forks the cron tab and makes the child the active
  session.
- A pod run: a cron tab whose reply is refused shows the hint; the button opens a forked
  chat that holds the transcript and runs the refused tool. Screenshots in the PR.

## Backward compatibility

The refusal itself is unchanged, so old clients show the pill as today. The new field
is optional on the pill.

## Security considerations

- The hint grants nothing. The child gets the dashboard profile because that is what
  forking does today, and a person must click.
- The fork copies the cron transcript into a persistent dashboard chat. That is the
  existing fork behaviour; the hint only makes it easier to find.
- Scheduled, unattended runs never see the hint, and the hint needs a person's click,
  so no agent can fork itself out of its profile.

## Alternatives considered

- **A one-time grant on the cron tab.** Rejected: the next scheduled run wakes in the
  same session, so the grant could reach an unattended run; scoping it to one turn
  needs a new governance primitive.
- **A permanent banner on every cron tab.** Simpler to build, but it shows on tabs
  where nobody needs it. Reopen if Phase 1 finds refusals that do not pass through
  the deny branch.
- **Loosen the cron profile.** Rejected in #33992: the lock is right for unattended
  runs.

## Open questions

1. Should the hint also show on a refusal whose decision layer is `policy` (the
   boot-frozen ceiling),
   where forking does not help? This RFC says no: the fork would be refused too.
