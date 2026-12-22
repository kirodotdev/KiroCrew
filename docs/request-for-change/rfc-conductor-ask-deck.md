---
title: Conductor asks above the message box, the Board's Needs your input rows kept on screen in the conductor chat until each is answered
status: in-progress
author: Pearcekieser, with Kiro Crew
created: 2026-12-22
last-audited: 2026-12-22
audited-at: 81433d10
doc-pr: null
implementation-prs: [56785]
tracking-issues: [56784]
supersedes: []
superseded-by: []
---

# RFC: Conductor Asks Above the Message Box

**Status:** in-progress. [#56785](https://github.com/kirodotdev/KiroCrew/pull/56785)
builds all of it, and nothing of it is on main. Main was read at `81433d102b` and
the change at #56785 head `bf0d10abd5`. Where this document and the code differ,
the code wins.

## Summary

A conductor mode chat shows a "Needs your input · N" deck above its message box,
in the main pane and in a Split View pane. Each row in the deck is the Board's own
Needs your input row for one ledger item: what the conductor needs, why only the
person can decide, each answer with what it leads to, and the conductor's pick
with its reason. The rows come from the same board read and the same
`awaits_person` test as the Board, so the chat and the Board always show the same
asks in the same words. A button only drafts the answer in the message box, and
the person sends it. The person can fold the deck to one line. An ask recorded
after the fold opens it again. The design adds no agent tool, route, stored
server state or prompt text.

## Motivation

### Current state

- A conductor records a question for the person with `work_ask_record`
  (`item_id`, `what`, `why`, `options` with an `outcome` each, `pick`,
  `pick_why`). The store stamps `written_at` (`apply_ask_record` in
  `src/kiro_crew/work_ledger_writes.py`) and refuses an unknown `item_id`.
- `awaits_person` in `src/kiro_crew/dashboard/handlers/work_ledger_board.py`
  decides whether an item waits on the person. The item needs a current ask
  record (`ask_stands`: no newer worker report and no person steer since the
  ask), and its worker's turn must not be running. Every "needs you" reader uses
  this one test: the Board's Needs your input, the sidebar's crew count
  (`crew_work.person`, from `src/kiro_crew/dashboard/crew_work.py`), the
  goal-board facts and the warm welcome.
- The dashboard draws the record in one place: the Board's Needs your input list
  in the side panel (`personAsks` and `PersonAskRow` in
  `website/src/pages/chat/command-center/ConductorModeCrewPanel.tsx`). The person
  may have closed the panel, and on a phone it sits behind a sheet.
- In the chat, the question exists only in the reply that asked it. The
  `[OPTIONS:]` chips come from the newest reply only
  ([decision of 2026-09-13](../decisions/2026-09-13-options-are-read-from-the-newest-reply-only.md)),
  so the next patrol reply removes them.
- The conductor prompt (`_CONDUCTOR_WORK_LEDGER_PROTOCOL` in
  `src/kiro_crew/agent_parts/spec_prompts.py`, step 4) tells the conductor to
  call `work_ask_record` when it puts a worker's `blocked` or `question` report
  that names a person in front of them.

### Problems

A conductor's patrol keeps replying about other work after it asks. The reply
that held the question, with its background and options, scrolls out of view
within a few cycles. Later replies say "still needs you" or "need input on 03 and
04", which tells the person nothing about what they are deciding. The person then
scrolls back through patrol replies, or asks the conductor to explain again,
while the workers that need the answer stay parked.

Conductors work around this by restating every question in full in each cycle.
That makes every patrol reply long and hides what changed. In one conductor chat
on the author's machine, the same question was restated in about 20 replies over
a day. In a second chat, the person asked "give me more details, help me
understand what I am deciding" after a run of "Still needs you" replies.

## Goals

- Every ask that waits on the person stays on screen in the conductor chat, with
  what, why, the answers and their outcomes, and the pick, until it is answered.
- The chat and the Board show the same asks, in the same order, with the same
  words.
- No new agent tool, route, stored server state or prompt text.
- The person stays in control. A button drafts a reply and never sends it.

## Non-goals

- Changing how an ask is recorded or ended (`work_ask_record`, `decide`, `close`,
  a person's steer, a newer worker report) or what `awaits_person` decides.
- The conductor prompt and the goal-conductor skill. Open questions 2 to 4 name
  the changes there that this RFC does not make.
- Plain chats and Bot chats. That is the waiting-on-you card of
  [#39294](https://github.com/kirodotdev/KiroCrew/pull/39294) and
  [#39616](https://github.com/kirodotdev/KiroCrew/pull/39616).
- Slack and other channel surfaces.
- `[OPTIONS:]` chips. They stay newest-reply-only.

## Design

### Where it shows

`ConductorAskDeck` (`website/src/pages/chat/command-center/ConductorAskDeck.tsx`)
mounts in the message box band, one line above `CrewApprovalCards`, only for a
conductor root (`crewModeRoot`). The main chat mounts it in `ComposerDockView.tsx`
with the `insertReply` callback that `ChatPage.tsx` passes. A Split View pane
mounts it in `ChatPane.tsx` with that pane's own draft merge.

### What it reads

- The chat row's `crew_work.person` count. While the count is 0, the deck makes
  no board read and draws nothing. A chat with nothing waiting costs nothing.
- While the count is above 0, `GET /api/crew-board` under the Board's own query
  key (`crewBoardQueryKey`) and cadence (`CREW_BOARD_POLL_MS`, 10 seconds). One
  cache serves the deck and the Board.
- The rows are `personAsks(items, covered)`: the items that pass
  `awaits_person` and carry `ask.what`. An item whose worker waits on a tool
  approval is left out, because that approval has its own card, as on the Board.
- The rows keep the Board's order, the instant each item was created
  (`milestonesByDispatch`), so a row keeps its place when the conductor records
  its ask again.

### Each row

`PersonAskRow` moves from `ConductorModeCrewPanel.tsx` to its own module,
`PersonAskRow.tsx`, with the same markup and test ids. The panel imports it and
still exports `personAsks`. A row shows the item's title, what, why, one button
per answer with its outcome, the pick marked with its reason, Write a reply, and
Skip question. Skip question is the Board's existing dismiss, a person steer
through `POST /api/crew-board/action`.

An answer button drafts `About "<task>" (<id>): <answer>` into that pane's
message box and focuses it. Nothing is sent until the person presses send.

### Fold

The heading "Needs your input · N" is a button inside an `h3`, with
`aria-expanded` and `aria-controls`. Folded, the heading line names the tasks
that wait, and the list stays in the tree as `hidden`.

The fold is kept per browser in `localStorage` under `mc-conductor-asks-folded`,
as `{ root: written_at of the newest ask at the fold }`, for at most 50 roots.
The mark is the ledger's stamp, not the browser clock, so a browser clock that
runs ahead of the gateway cannot keep a later ask folded. Stamps compare as
parsed instants, because the ledger writes each stamp in the writing host's own
offset (`_now_iso` in `src/kiro_crew/work_ledger_records.py`). An ask written
after the mark opens the deck again. An ask with no stamp, or a stored mark that
does not parse, also shows the deck.

### Size

The rows scroll in their own box, at most 35% of the small viewport height, so a
long deck never pushes the message box off screen. A fade at the bottom edge
(`MORE_BELOW_MASK`) shows while more rows sit below, with no scrollbar at rest.

## Relation to the 2026-09-13 decision

That decision removed the "Waiting on you" card of
[#10173](https://github.com/kirodotdev/KiroCrew/pull/10173), which sat above the
composer, because it re-surfaced a stale `[OPTIONS:]` turn that it found by a
backward scan. People read it as a live question. The deck differs on each
point:

- It reads no transcript and no `[OPTIONS:]` line. Each row is a record that the
  conductor wrote with a tool.
- It shows a record only while that record passes `awaits_person`. A person's
  steer, a newer worker report, `decide` and `close` each end the record, and the
  next board read drops the row.
- Its label is the Board's "Needs your input", the same words as the side panel,
  not "Waiting on you". Tool approval cards keep their own shape below it.
- The chips stay newest-reply-only. The decision's remedy, that a loop still
  blocked on the person restates its options in its newest turn, does not
  change. Open question 2 asks whether it can.

## Migration plan

### Phase 1: the deck ([#56785](https://github.com/kirodotdev/KiroCrew/pull/56785))

One pull request, frontend only. Exit criteria, each pinned by a test in
`ConductorAskDeck.test.tsx` or `ChatPage.composerDock.test.tsx`:

- While `crew_work.person` is 0, there is no board read and no deck.
- The deck lists the Board's items in the Board's order, by instant, and leaves
  out an item whose worker waits on a tool approval.
- A button calls the draft callback only, and nothing is sent.
- A fold stores the newest ask's ledger stamp. An ask written after it, compared
  as an instant across offsets, opens the deck again.
- A conductor root's band mounts the deck, and a plain chat's band does not.

This RFC proposes no later phase. Open questions 2 to 4 would each need their own
issue and a maintainer's ruling.

## Backward compatibility

The change is additive. A gateway that sends no `ask` on board items draws no
rows, because `personAsks` needs `ask.what`. The Board keeps the same rows, test
ids and exports. The deck adds one `localStorage` key, and removing it unfolds
every deck. A revert removes the deck whole, and a stored fold record is then
unused.

## Security considerations

- No new route. The deck uses the owner-gated `GET /api/crew-board`
  (`require_owner_dashboard_request` in `api_work_ledger_board`) and the Board's
  existing dismiss action.
- The ask text is written by a model. The row renders it as plain React text, as
  on the Board, with no markdown, HTML or links.
- A button only fills the message box. The person reads the draft before sending.
- The `localStorage` record holds session keys and ledger stamps that the
  browser already reads, at most 50 entries.

## Alternatives considered

1. **The agent-pinned waiting-on-you card** of #39294 and #39616. It adds a tool
   and a gateway store, for any chat. For a conductor's asks it would duplicate
   the work ledger's record, and the #39294 draft itself sends ledger asks to
   `work_ask_record` and never pins a card for them. The deck covers that
   conductor case, and the two do not overlap.
2. **Open the side panel's Board when an ask arrives.** It takes width from the
   chat, and on a phone the panel is a sheet that covers the chat.
3. **Restate every question in every reply.** This is today's workaround. It
   makes every patrol reply long and hides what changed.
4. **Pin the reply that asked.** A reply has no structured record, and an answer
   or a newer report would not end the pin.

## Open questions

1. Is the deck right on by default in every conductor chat, with no setting? The
   author recommends yes, because it shows only while an ask waits and folds to
   one line.
2. Can a conductor stop restating a recorded ask in each patrol reply and point
   at the deck instead? That changes `_CONDUCTOR_WORK_LEDGER_PROTOCOL` and the
   goal-conductor skill, and it touches the remedy line of the 2026-09-13
   decision. It is not part of this RFC.
3. Must a recorded ask survive a newer worker report? Today `ask_stands` ends the
   record when a report follows the ask, as section 3.11 of
   [rfc-delayed-task-brief.md](rfc-delayed-task-brief.md) and its needs-you
   amendment of 2026-11-18 decided. A worker's progress report can therefore drop
   a question the person has not answered. It is not part of this RFC.
4. Must every question the conductor puts to the person get a record?
   `work_ask_record` needs an `item_id`, and the prompt asks for a record only
   when the conductor relays a worker's report. A question that belongs to no
   item has no record and no row. It is not part of this RFC.
