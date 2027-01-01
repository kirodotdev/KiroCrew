---
title: The dashboard agent may offer a "keep waiting" choice as a note chip, which costs no model turn
summary: "Accepted 2026-12-09 by maintainer iamwhatever in a [review of #45797](https://github.com/kirodotdev/KiroCrew/pull/45797#pullrequestreview-6256730712). Phase 1, the note chip, is built by [#45751](https://github.com/kirodotdev/KiroCrew/pull/45751) and, for `ChatEmbed`, [#46627](https://github.com/kirodotdev/KiroCrew/pull/46627). Phase 2, the agent rule this document records, is not built: verified at `447b400e1f`, `_DIFF_RULE_DASHBOARD` (`output_contract.py`) teaches no `option-action` tag; [#50036](https://github.com/kirodotdev/KiroCrew/issues/50036) tracks it. Answers [#45629](https://github.com/kirodotdev/KiroCrew/issues/45629)."
status: partial
author: rnoack1, with kirocrew
created: 2026-12-02
last-audited: 2026-12-09
audited-at: 447b400e1f
doc-pr: 45797
implementation-prs: [45751, 46627]
tracking-issues: [45629, 50036]
supersedes: []
superseded-by: []
---

# RFC: The dashboard agent may offer a "keep waiting" choice as a note chip, which costs no model turn

Status: accepted on 2026-12-09 by maintainer iamwhatever, in a [review of #45797](https://github.com/kirodotdev/KiroCrew/pull/45797#pullrequestreview-6256730712). Code references were read on main at `447b400e1f`. This document changes no code. It records one product-shape decision: a new rule in what the default dashboard agent is told to do. Phase 1, the note chip, is built: [#45751](https://github.com/kirodotdev/KiroCrew/pull/45751) and, for the embedded chat, [#46627](https://github.com/kirodotdev/KiroCrew/pull/46627). It shipped without that rule. Phase 2, the rule, is not built; [#50036](https://github.com/kirodotdev/KiroCrew/issues/50036) tracks it.

## Summary

When a choice the agent would offer only keeps things waiting, such as "Wait for the review", the default dashboard agent may offer it as a note chip instead of an `[OPTIONS:]` label. It does so by ending the reply with `<!-- option-action:note=<label> -->`. The dashboard shows an "Add to chat as a note: <label>" chip. A click writes the label into the chat as the person's note and starts no model turn.

## Motivation

### Current state on main

- The dashboard already renders a note chip (`NoteChip` in `website/src/components/FollowUpBar.tsx`, and `useEmbedNoteChips` for `ChatEmbed`), but no agent is told to write its tag. So an agent's wait choice is still an `[OPTIONS:]` chip, and a click on that is sent as a user message, which starts a turn. When the agent waits on something outside the chat (a review, CI, another session, a person), it often ends with a choice such as "Wait for the review". Clicking it spends a whole turn whose only job is to note the choice.
- [#45629](https://github.com/kirodotdev/KiroCrew/issues/45629) measured 300 such picks on one host over 14 days: a median of 84 s and 2 tool calls per turn, about 106 hours of turn time in all. In 236 of the 300 the turn made one fixed call to record the wait; in 36 it called no tool.
- The `option-action` family is already a control tag. The control-tag comment in `src/kiro_crew/constants.py` names it, and `_is_string_tag_line` matches the whole family (`_STRING_TAG_FAMILIES = frozenset({"option-action"})`), so every channel already strips a `note=` tag from its copy of a reply.
- The note route `POST /api/chat/slots/{slot}/note` (`api_chat_slot_note` in `src/kiro_crew/dashboard/chat_api/slot_note.py`) already writes a visible note line plus silent context for the next turn, with no turn.
- No agent is told to write any option-action tag today. The close chip of [rfc-agent-offered-close-chip.md](rfc-agent-offered-close-chip.md) was removed by the decision [2026-12-04-the-dashboard-offers-no-agent-close-session-chip.md](../decisions/2026-12-04-the-dashboard-offers-no-agent-close-session-chip.md): the dashboard rules do not teach the `close=` tag, and a close tag an older reply carries renders as nothing. So the note rule needs its own record, and it must not bring the close tag back.

### The decision this records

The dashboard's critical rules (`_DIFF_RULE_DASHBOARD` in `src/kiro_crew/context_assembly/output_contract.py`) gain one rule, so every dashboard session's agent may offer a wait choice as a note chip. That changes a default, which is why it needs this record.

## Goals

- A person can answer "keep waiting" with one click and no model turn.
- The answer stays in the session: scripts, hooks and the next turn can read it.
- The choice reads as an answer: the chips above it are not offered again, after a reload too.

## Non-goals

- Any choice that needs the agent to act. Those stay ordinary `[OPTIONS:]` chips.
- Deciding what "wait" means. The note carries the label; whoever reads it decides.
- Other channels (Slack, Discord, Webex, the CLI). The backend strip already hides the tag there.
- More than one note chip per reply.
- Any other option action, including the removed `close=` chip.

## Design

### The rule

The dashboard variant of the critical rules gains this text. The channel and sub-agent variants do not.

> When a choice you would offer only keeps things waiting (for a review, CI, another session or a person) and needs nothing from you, offer it as a note chip instead of an [OPTIONS:] label: end the reply with `<!-- option-action:note=<label> -->` on its own line, after any [OPTIONS:] line, where `<label>` is that choice in the user's voice (e.g. `<!-- option-action:note=Wait for the review -->`). Offer at most one. A click writes the label into this chat as the user's note and starts no turn; you see it as background context on the next message. Never offer a note for a choice that needs you to act.

The dashboard's copy of the `[OPTIONS:]` last-line rule then names one `note=` line as the only line allowed after `[OPTIONS:]`. It names no `close=` line, so the rule keeps the 2026-12-04 decision.

### The chip (built by #45751 and #46627)

- It renders after the content chips, reading "Add to chat as a note: <label>". A reply offers at most one (`MAX_NOTE_OFFERS = 1` in `website/src/app-sdk/protocol/optionActionTag.ts`).
- One click posts the label to the note route with `optionAction: "note"`, so the row carries `meta.optionAction: "note"`. That row ends the follow-up scan the way a sent reply does.
- No note chip shows while the session's turn runs. The route refuses a chip note mid-turn with a 409, because a held note would land below that turn's newer reply and read as its answer.
- A failed post shows an error notice with the agent hand-off and leaves the chip live.
- It renders in the main chat, a split-view pane, an embedded side panel and an app's `ChatEmbed`. In `ChatEmbed` it posts through the app's scoped client, so the app's `allowedApiPaths` grant gates it (#46627).

## Migration plan

1. **The chip, no rule.** Built: [#45751](https://github.com/kirodotdev/KiroCrew/pull/45751), and [#46627](https://github.com/kirodotdev/KiroCrew/pull/46627) for `ChatEmbed`. The tag is read and rendered, but no agent is told to write it.
   Exit criteria: a reply ending in the tag shows one note chip; a click writes one marked note row and no assistant row; no chip shows mid-turn or after the note row.
2. **The rule.** Tracked by [#50036](https://github.com/kirodotdev/KiroCrew/issues/50036). One PR adds the rule above to `_DIFF_RULE_DASHBOARD` and updates the last-line rule.
   Exit criteria: the rule is present only in the dashboard variant; every example tag in it is stripped by `strip_control_comments`; a real dashboard session offering a wait choice ends with the tag.

## Backward compatibility

Nothing is taken away. A reply without the tag renders as today, and a note posted without `optionAction` is written as today. Agents that ignore the rule keep offering wait choices as `[OPTIONS:]` labels, which still work.

## Security considerations

The label is model-written text. It is written into the session as a note, through the same route and the same redaction as any other note. The tag reader is the shared line reader (`isStringTagLine`), mirrored by the backend's `_is_string_tag_line`, so the chip and every channel's strip agree on every line.

## Alternatives considered

- **No producer, renderer only.** This is phase 1. On its own it helps only users whose own steering writes the tag.
- **An opt-in setting for the rule.** Keeps the default unchanged, but few users would find it, so it is close to no producer.
- **A hook event fired by the chip, handled by an app script.** More moving parts, and the next turn never sees the choice.
- **Each app drawing its own wait button.** Works only on that app's page, and every app rebuilds it.
- **Up to three note chips per reply.** One wait choice covers the case #45629 measured, and the chip already caps a reply at one (`MAX_NOTE_OFFERS`).

## Open questions

1. Should the rule also cover a choice to stop waiting ("Stop watching the PR"), which also needs no turn when a script reads the note? The rule covers only keeping things waiting today.
