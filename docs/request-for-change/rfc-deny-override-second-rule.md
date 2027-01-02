---
title: Deny-rule override -- a command that breaks two overridable rules can reach the second rule's card
summary: "Nothing built; it changes no code. Answers [#28547](https://github.com/kirodotdev/KiroCrew/issues/28547); a maintainer ruling is requested. Verified at `b6868b211a`: after an allow on a deny-rule override card, `_rejudge_overridden_call` in `dashboard/chat_turn/tool_approval.py` returns only the second rule's refusal text, and `_on_permission_prompt` in `dashboard/chat_turn/permission_prompt.py` refuses the call with `deny_override_still_denied` and stores nothing, so a command that breaks two overridable rules never runs through an override (`test_a_command_breaking_two_overridable_rules_cannot_be_waived`). The document compares a second card on the same request (recommended, capped at two), one card listing every rule, carrying the first waiver to the retry, and keeping the refusal."
status: draft
author: JLargent42
created: 2026-12-01
last-audited: 2026-12-01
audited-at: b6868b211a
doc-pr: null
implementation-prs: []
tracking-issues: [28547]
supersedes: []
superseded-by: []
---

# RFC: Deny-rule override for a command that breaks two overridable rules

**Status:** draft. Nothing is built, and this document changes no code. It asks
a maintainer to pick one of the options in *Options* and to answer the questions
in *The questions for the maintainer*. The change would add a mechanism to the
security gate, so it waits for that ruling before any code is written.

Answers [#28547](https://github.com/kirodotdev/KiroCrew/issues/28547). It extends
[rfc-deny-session-override.md](rfc-deny-session-override.md), whose
*Alternatives considered* section names this case and points here.

**Where the code facts come from.** Every code fact was read at `origin/main`
`b6868b211a`. A citation names the file and a symbol in it, not a line number.
Paths that start with `test/` or `website/` are from the repository root; every
other path is under `src/kiro_crew/`.

## 1. Summary

A person can override one command deny rule on an approval card, for one call
or for the session. When one command breaks two overridable rules, A and B, the
card names A. Whatever the person answers, B still refuses the call, nothing is
kept, and a retry shows A's card again. The person never sees a card for B, so
the command can never run through an override.

This RFC proposes that the second judgement, the one that runs after the person
allows A, may raise a second card for B on the same request. The call runs only
when the person allowed both rules. A is held for that one call while B's card
is open and is never stored on the slot unless the call runs. At most two cards
are raised for one call.

## 2. Motivation

### 2.1 What main does today

- The gate walks `GATE_TIERS` (`hooks.py`) in order and returns the first
  verdict a tier hands back (`HookManager.judge`, `hook_runtime/hook_manager.py`).
  `deny-rules` is the fifth tier; the tiers after it (`mcp-auto-deny`,
  `search-target`, `governance`, the `spec-*` tiers) only run when it passes.
- Inside the tier, `_tier_deny_rules` (`hook_runtime/gate_tiers.py`) asks
  `PolicyAuthority.is_denied` about each deny target and returns the first
  refusal. `security.is_denied` (`security/deny_gate.py`) takes a `waived`
  set. A return site whose key is waived asks `_DenyWaiver`, which writes a
  `deny_exception` audit event and steps aside, so evaluation goes on and a
  second rule still refuses under its own key.
- When the tier refuses, `override_offer_key` (`dashboard/deny_override.py`)
  decides whether a card may be offered. The turn stores one
  `DenyOverrideOffer` on `turn._deny_override` (`dashboard/chat_turn/tool_approval.py`).
- `_on_permission_prompt` (`dashboard/chat_turn/permission_prompt.py`) draws
  one card, registers one future with `register_approval`
  (`dashboard/state_parts/slot_turns.py`) and waits for it.
- On an allow, `_rejudge_overridden_call` (`tool_approval.py`) judges the call
  again with `_override_waivers`: the card's key plus the session keys that
  apply to this request. It returns only the refusal text. The tier it came
  from is dropped.
- If that second judgement still refuses, `_on_permission_prompt` calls
  `_refuse_overridden_call` with `why="deny_override_still_denied"` and returns.
  For "Allow for this session", `slot._deny_waivers.add(...)` runs only after
  the second judgement allowed the call. This is the owner's ruling recorded in
  rfc-deny-session-override.md.
- The refusal row in the transcript and the steer the agent reads both carry
  B's reason. So the person can see B's key in that row, but has no card to
  answer it.
- `test_a_command_breaking_two_overridable_rules_cannot_be_waived`
  (`test/test_deny_session_override.py`) pins this: two attempts give two cards,
  both naming A, no waiver kept, `approve_tool` never called.

### 2.2 The problem

A command that wipes a directory and opens a file's permissions in one line
can break a `wipe` rule and a `permissions` rule (two families in
`_FAMILY_BY_RULE_PREFIX`, `dashboard/deny_override.py`). Both are overridable.
The pinning test models this with two scripted keys, a recursive delete and a
`chmod 777`. Which real commands break two catalog rules at once was not
measured. Today the person's only ways forward are the ones the first RFC set
out to replace: turn rule B off in Settings for every session, split the
command, or run it in a terminal.

### 2.3 Who it affects

Only the owner, in a dashboard session they drive, on a backend whose
sub-agent calls are marked (`AcpEvent.child_calls_marked`), with
`agent.deny_override` on. Every other surface already gets a flat refusal and
keeps it. No data on how often a command breaks two overridable rules was
found; the issue is labelled `P99` and `parked`.

## 3. Goals

- A command that breaks exactly two overridable `deny-rules` keys can run once
  the person has allowed each key on its own card.
- Each card stays a grant of one rule, read on its own.
- Nothing is stored on the slot for a call that does not run.
- Every rule and surface that gets no card today still gets none.

## 4. Non-goals

- No change to which keys are overridable. Self-guard keys
  (`deny_key_is_self_guard`), governance pins, companion `SecurityOverlay`
  patterns, sub-agent calls, unmarked backends, and turns the owner did not send
  stay out, exactly as `slot_may_override` and `override_offer_key` hold them.
- No override for a refusal from any tier other than `deny-rules`.
- No card for a third rule. A third overridable key is refused flat, as today.
- No Slack card, no Settings view of active overrides.
- No change to how `is_denied` walks its return sites.

## 5. Options

### Option 1: a second card on the same request (the issue's shape, recommended)

When the second judgement after an allow on A refuses in the `deny-rules` tier
with a key B that `override_offer_key` would offer, and B is not A, the turn
draws a second card for B on the same `request_id`:

1. `_rejudge_overridden_call` returns the whole `ToolHookResult` (action, tier,
   reason) rather than only the reason text.
2. `DenyOverrideOffer` gains a field for the keys already allowed for this call
   (A, with the scope the person chose). The second offer carries A.
3. `_on_permission_prompt` draws B's card, registers a new future for the same
   request id, and waits as it does for A. The first future is already done, so
   `register_approval` replacing it in `_approval_futures` loses nothing.
4. On an allow on B, the call is judged a third time with {A, B} plus the
   session keys. If it passes, it is approved, and the transport floor
   (`permission_floor.refusal_for`, reached through `approve_tool(deny_waivers=...)`)
   gets the same set. If it refuses on anything, the call is refused with that
   reason and no second offer is made.
5. Session keys are stored only now. A key whose card said "Allow for this
   session" goes into `slot._deny_waivers`; a key allowed once is not stored.
6. A reject, a timeout, `agent.deny_override` turned off while B's card shows,
   or any answer but the owner's override click on B, refuses the call as
   `deny_override_declined` today does. A is dropped with it.
7. `_note_override_used` writes one transcript line per key, and the
   `tool_invocation` record names both keys and their scopes.

Cost:

- Backend: about one function's worth of change in each of
  `permission_prompt.py` and `tool_approval.py`, and one field on
  `DenyOverrideOffer`. The approve route `_deny_override_answer_refusal`
  (`dashboard/chat_api/slot_approve.py`) needs no change if the second card is
  a new permission row: it checks the newest row for the request id
  (`is_deny_override_card`) and the row's `request_mid`.
- Dashboard: one new string on B's card saying the person already allowed A
  for this call. It goes in the `denyOverride` block of the dashboard
  catalog (`website/src/i18n/locales/en.manual.json`) and its translations.
- Tests: the pinning test above flips, and new cases cover the paths in
  *Rollout and test plan*.

Risk:

- **Click-through.** An agent under prompt injection could build a command that
  breaks two rules so the second card reads as a formality. The cap of two
  cards, and a second card that names A and B plainly, are the limits.
- **Approval time.** Both cards share the turn's budget. B's card waits for
  what is left of `_approval_window`; a short turn may time out on B.
- **Hooks.** PreToolUse hooks for an override call fire on the approval
  (`turn._pre_tool_hooks_fired` is false for it). They must fire once, after
  the last card, not once per card.

What it breaks: the pinned test, by design. No public contract changes: the
card row, the two decisions in `DENY_OVERRIDE_ACTIONS` and the approve route
are reused.

### Option 2: one card naming every overridable rule

The first card lists A and B, and one allow covers both.

Cost: to name B before the person answers, the gate must find B. Today the only
way to find B is to judge the call with A waived, and that writes a
`deny_exception` event for A (`_DenyWaiver.__call__`) before anyone allowed A.
So this option needs a new probe mode in `security.is_denied` that lists every
refusing key without auditing a step-aside. That touches the return sites in
`security/deny_gate.py`, the most sensitive file in this flow. The card UI also
changes from one rule to a list.

Risk: one click grants several rules, and the person may not read past the
first. A probe mode in the gate is a second code path that must stay in step
with the real one.

What it breaks: the first RFC's rule that one card waives one rule.

### Option 3: carry A to the next retry

When B still refuses, keep A on the slot, keyed by the command text, so the
agent's retry skips A and shows B's card.

Cost: small in code.

Risk and what it breaks: it stores a waiver for a call that did not run, which
the owner's ruling forbids ("Allow for this session" keeps the key only after
the call it was granted for passed). A key tied to command text also breaks
when the agent changes one character, and widens if it is tied to less. Not
recommended.

### Option 4: keep the refusal (today)

Cost: none. A clearer refusal line could tell the person that a second rule, B,
also blocks the command, and where to turn it off. That is copy only.

Risk: none added. It fails closed.

What it breaks: nothing. The command keeps having no override path at all.

## 6. Recommendation

Option 1, capped at two cards per call. Reasons:

1. Each card still grants one rule, which is the first RFC's core rule.
2. Nothing is stored for a call that does not run, which keeps the owner's
   ruling on "Allow for this session".
3. The gate already takes a set of waivers end to end (`GateFacts.deny_waivers`,
   `HookManager.on_tool_call`, `permission_floor.refusal_for`). The change is in
   the turn's card flow, not in `security/deny_gate.py`.
4. The cap keeps the worst case at two clicks and matches the issue's scope.

If the maintainer judges the click-through risk too high for a `P99` item,
Option 4 with the clearer refusal line is the fallback.

## 7. Security considerations

- The trust boundary is unchanged: only the owner's own dashboard click on the
  live card row answers either card (`_deny_override_answer_refusal`,
  `override_decision`).
- Every key the third judgement waives goes through `waivable_keys` and
  `_DenyWaiver`, so pins, overlay patterns and self-guard keys are dropped there
  even if the turn passed them.
- A pin or overlay pattern that lands between the two cards wins: the third
  judgement drops it and refuses.
- A refusal on any card refuses the whole call. There is no partial approval.

## 8. Backward compatibility

Compatible: every refusal that gets no card today still gets none, byte for
byte. A command that breaks one overridable rule sees exactly today's single
card.

## 9. Rollout and test plan

One PR after the ruling, behind the existing `agent.deny_override` switch. No
new setting.

Exit criteria, each a test in `test/test_deny_session_override.py`:

- Two overridable keys, both allowed once: two cards, A then B; the call is
  approved with {A, B} at the floor; `slot._deny_waivers` stays empty.
- A for the session, B once: after the call runs, only A is stored.
- Reject or timeout on B: the call is refused with B's reason; nothing stored;
  `approve_tool` not called.
- B pinned, an overlay pattern, or a self-guard key: no second card; refusal as
  today.
- Three overridable keys: two cards, then a flat refusal on C.
- `agent.deny_override` turned off while B's card shows: refused.
- PreToolUse hooks fire once for the call.
- A dashboard test that B's card shows the "already allowed A for this call"
  line.

Then update rfc-deny-session-override.md (*What each answer does* and
*Alternatives considered*) and this document's `status` in the same PR.

## 10. What could not be verified

- How the dashboard picks which pending card to show when two permission rows
  share a request id, one resolved. `is_deny_override_card` and
  `_mark_permission_resolved` (`dashboard/state_parts/transcript_rows.py`) both
  read the newest row, which suggests it works, but the frontend in
  `website/src/components/chat-input/approval.ts` was not traced end to end.
- Whether any backend times out the held permission request while a second
  card waits. The first card already holds it the same way, but no backend was
  run.
- How often real commands break two overridable rules. No data was found.

## 11. The questions for the maintainer

1. Which option: 1 (a second card, recommended), 2 (one card listing every
   rule), 3 (carry A to the retry), or 4 (keep the refusal)?
2. If Option 1: is the cap two cards per call, with a third rule refused flat?
3. If Option 1: when the person picks "Allow for this session" on one card and
   "Allow once" on the other, is storing only the session key, and only after
   the call runs, the right reading of the earlier ruling?
