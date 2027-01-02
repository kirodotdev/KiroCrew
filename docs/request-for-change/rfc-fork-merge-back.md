---
title: Fork merge-back, bring a fork's results home as an edited summary card
summary: "The backend is on main; the dashboard is not. Answers [#3816](https://github.com/kirodotdev/KiroCrew/issues/3816); acceptance requested from a maintainer. Verified at `3b076d02ff`: `dashboard/chat_merge_back.py` serves `POST /api/chat/slots/{slot}/merge-back/draft` and `POST /api/chat/slots/{slot}/merge-back` ([#17165](https://github.com/kirodotdev/KiroCrew/pull/17165)), delivered through `deliver_note` as an `inject` row carrying `meta.mergedFrom`, and a merged fork's reopen is pinned by `expected_created_at` ([#34274](https://github.com/kirodotdev/KiroCrew/pull/34274)); no dashboard surface calls the routes. The menu row, dialog and card are the open [#15957](https://github.com/kirodotdev/KiroCrew/pull/15957). Also proposes, in a later phase, a dot on a fork with messages its parent lacks and a reminder on closing or leaving it, counted by `plan_merge` with no model call; at `358c27f629` main has neither."
status: draft
author: unstablebrainiac
created: 2026-11-23
last-audited: 2026-11-23
audited-at: 3b076d02ff
doc-pr:
implementation-prs: [17165, 34274, 15957]
tracking-issues: [3816]
supersedes: []
superseded-by: []
---

# RFC: Fork merge-back

- Status: draft. Acceptance is requested from a maintainer; the status flips to
  `accepted` when one records it here. The backend half is already on main:
  [#17165](https://github.com/kirodotdev/KiroCrew/pull/17165) (the two routes,
  merged 2026-11-07 by maintainer bolichen97) and
  [#34274](https://github.com/kirodotdev/KiroCrew/pull/34274) (a merged fork's
  reopen pinned to its transcript, merged 2026-11-10). The dashboard half is the
  open [#15957](https://github.com/kirodotdev/KiroCrew/pull/15957), which waits
  on this decision. No maintainer acceptance of the feature as a whole is
  recorded, so the status stays `draft`.
- Every statement about today's code was checked against `main` at
  `3b076d02ff` and is cited by file and symbol. §5.6 and the statements it
  makes about today's code were checked against `main` at `358c27f629`.
- Answers [#3816](https://github.com/kirodotdev/KiroCrew/issues/3816), where
  KiroCrewCaptain asked for the design through this process (2026-10-08) and a
  maintainer triage pass (bolichen97, 2026-09-25) left one question open:
  archive the fork after a merge, or keep it writable and merge incrementally.
  §8 records the answer this design takes.

## 1. Summary

A fork lets a person try something on the side without cluttering the chat
they came from. When the side trip pays off, nothing brings its result back.
This RFC records the design built for that: a fork gets **Merge into parent…**
in its session menu. The dialog drafts a short summary of the fork's new
messages, the person edits it, and **Merge** writes exactly that text into the
parent as a card. The parent's agent reads the card on its next turn. The fork
stays open, and a later merge covers only what the parent does not have yet.

## 2. Motivation

### Current state

- Forking exists (`dashboard/chat_fork.py`). A fork records its parent in
  `forked_from` and, since #34274, the parent transcript's creation stamp in
  `forked_from_created_at`.
- On main, `dashboard/chat_merge_back.py` serves
  `POST /api/chat/slots/{slot}/merge-back/draft` (`api_chat_slot_merge_back_draft`)
  and `POST /api/chat/slots/{slot}/merge-back` (`api_chat_slot_merge_back`),
  registered in `dashboard/routes/chat.py`. No dashboard surface calls them.
- In the dashboard, the parent link is display-only. Without #15957 a person
  can only copy and paste.

### Problems

1. A fork that pays off costs a manual copy and paste: find the useful
   messages, write a summary, paste it into the parent, then explain where it
   came from.
2. A skipped copy leaves the parent's agent without context the person already
   paid for. The parent then repeats work the fork did.
3. A pasted summary is sent as the person's own message and starts a parent
   turn they did not ask for.

### What the person gets

- One menu row on the fork replaces the copy and paste. The summary is drafted
  for them and ready to edit in a few seconds.
- Nothing lands until they press Merge. They read and edit the exact text the
  parent's agent will get, so a wrong or private line never leaves the fork
  unseen.
- The parent shows a card labelled "Merged from *fork* · N messages". Its link
  opens that fork, so anyone reading the parent can trace where the summary
  came from.
- The parent's agent is not started. It reads the card on the person's next
  message, so a merge never spends a turn or speaks for the person.
- The fork keeps working. Merging again later sends only the new messages.

### Use cases

**A. An investigation that finds the cause.** A person debugging a failing
deploy forks the chat to chase one hypothesis, a stale cache. Twelve messages
later the fork has the cause and the fix command. They open the fork's session
menu and pick **Merge into parent…**. The dialog shows "Summarizes 12 messages
not merged yet" and a five-line draft naming the cache key, the command and
the one test still unverified. They cut one line about a dead end and press
Merge. The dialog moves them to the parent, where the card sits at the end of
the transcript. They type "apply that fix", and the parent's agent answers
using the fork's findings without any of the fork's twelve messages in its
context.

**B. A long fork merged twice.** A person forks a planning chat to draft a
migration plan. After an hour they merge what they have: the draft covers 30
messages and the card lands. They keep working in the fork for another hour,
then merge again. The second draft covers only the 18 messages after the first
merge, because the cursor (`plan_merge`, `_through_cards`) skips the range the
parent's first card already holds. The parent ends up with two cards in order,
each naming its own message count, and no repeated content.

**C. The parent moved on, or closed.** A person forks, works for a while, and
meanwhile keeps talking in the parent. When they merge, the drafted text ends
with one sentence: "Messages sent here after the fork was made were not seen by
the fork." That tells the parent's agent the fork's view is older than its own.
If they closed the parent before merging, the draft is refused as
`parent_not_open` and the dialog offers **Open the parent chat**, which
reopens it pinned to the transcript the fork was copied from. If a new chat now
holds the parent's key, the reopen is refused instead of merging into the
wrong conversation.

## 3. Goals

- Bring a fork's results back into the chat it was forked from, as a summary
  that chat's agent reads on its next turn.
- The person approves the exact text before anything is written.
- A merge is visible in the parent, traceable to its fork, and survives a
  gateway restart.
- Repeated merges from one fork never send the same messages twice.

## 4. Non-goals

- Merging raw messages, a three-way merge, or a parent into a fork.
- Archiving or locking the fork after a merge.
- Undoing a merge.
- Merge-back for app tokens, agent tools or internal callers: both routes
  refuse a non-dashboard caller (`_non_dashboard_refusal`).
- Merging into a parent that takes turns outside the dashboard (a channel
  thread, a direct message, a scheduled job).
- Merging into a closed parent without opening it.

## 5. Design

### 5.1 Entry point

`MergeBackMenuItem` adds **Merge into parent…** to the session menu of a fork
only. It is greyed with its reason for a fork running a turn, an incognito or
temporary fork, or a parent outside the dashboard, so the person learns why
before any request.

### 5.2 Draft

The dialog calls the draft route. The route finds the fork messages the parent
does not hold yet, asks the background model for a hand-off note (`_PROMPT`,
at most 250 words, run through `run_bg_oneliner` at the `background` role),
redacts it (`_redacted`, `redact_via_context`) and returns `summary`,
`through` (the last covered message), `digest` (`covered_digest`, a hash of the
covered rows), the covered and remaining counts, and the parent key. The model
reads at most 40,000 characters of input (`_MAX_SUMMARY_INPUT_CHARS`), so a very
long fork is drafted in parts and the dialog says how many messages are left
for the next merge.

### 5.3 Edit and merge

The dialog opens the draft plus the gap sentence (use case C) in a text box with
a character count against `MAX_MERGE_SUMMARY_CHARS` (4,000, the deferred-note
bound). Draft again and closing ask before losing edits. Merge stays off while
the text is empty or only the gap sentence. Merge sends the text, `through` and
`digest`. The merge route refuses, before writing, a draft that no longer
matches the fork (`merge_draft_stale`), a range another merge already covered
(`already_merged`), a running fork, and a parent that is closed, deleted or
cannot be proven to be the one forked from (`_parent_identity`). Merges into
one parent take turns (`_merge_lock`), so two tabs cannot land the same range.

### 5.4 Delivery

The card is written through the existing `/note` path (`deliver_note`,
`dashboard/chat_api/slot_note.py`) as a visible `inject` row whose
`meta.mergedFrom` names the fork, its title, the message count, the covered
range and the fork transcript's identity. That row is in the parent's
transcript, so the card survives a restart, which closes the durability gap the
2026-09-25 triage found in #4904. The context half reaches the parent's agent
on its next turn. A parent mid-turn holds the card until the turn ends, and the
dialog says so.

### 5.5 The card in the parent

`MergedFromLabel` shows "Merged from *fork* · N messages" above the summary.
The title is plain text. Its link resumes the fork with `expected_created_at`
set to the card's recorded identity, so a chat later created on the fork's key
is refused rather than opened.

### 5.6 Unmerged hint and close reminder

This answers the former open question 12, per a comment on this PR from
iretdx-tarumi-shuji. Their Crew is shared by several people. Forks pile up in
everyone's sidebar, and nobody can tell which ones still hold work the parent
lacks. So a fork stays open "just in case", or it is closed and its result is
lost.

**Today on main (`358c27f629`).** Nothing shows this. The slot list carries
`forked_from` and the fork point (`fork_point_mid`, `fork_point_ts`;
`SlotProjection` in `dashboard/slot_projection.py`), but no count of
unmerged messages. The dashboard's only fork surface is the "fork of
*parent*" tag (`parentKey` in `website/src/components/ChatPane.tsx`).
Closing a tab asks only about unsaved files and running shells
(`batchCloseConfirm`,
`website/src/components/TabCloseMenu.tsx`), never about a fork. #15957
shows a remaining count only inside the dialog, after a draft.

**The count.** "Messages the parent lacks" is `MergePlan.messages` from
`plan_merge` (`dashboard/chat_merge_back.py`), the number the draft
route already computes. The cursor starts at the fork's copy of the parent
(`_copied_prefix`): the rows copied when the fork was made carry the message
ids of the chat `forked_from` names. It then moves past every merge card
the parent holds for this fork (`merge_cards`, `_through_cards`). A never-merged fork counts everything
after the fork point. A merged fork counts only what came after its last
card. A fork whose last merge card was invalidated by an edit counts that
range again. No model call is made: the model runs only in the draft, and
only when the person opens the dialog.

**When it is computed.** The plan needs full reads of both transcripts
(`_read_inputs` in `dashboard/chat_merge_back.py`), so it never runs per
render or per sidebar poll. The gateway computes it off the event loop at
three moments and stores the result on the fork as `unmerged_messages`:

- when a fork's turn ends, at most one computation in flight per fork;
- when a merge from this fork lands, set from the merge route's own plan with
  no second read;
- when a fork is opened and its value is missing, as after an upgrade.

The value is saved in the fork's metadata, so the dots survive a restart.
It is a cache, not merge state. The merge cursor is still read from the
parent on every draft and merge, as today. The value is left empty
(`null`, no dot) when a merge would be refused anyway: an incognito or
temporary fork, or a parent outside the dashboard. A parent change that
alters the count without a fork turn or a merge from this fork is rare. One
example is a reply variant switched in the copied range. Then the dot may be
stale until the fork's next turn, and the dialog stays the authority.

**The hint.** A fork with `unmerged_messages > 0` shows a dot on its session
row and on **Merge into parent…**, with the count in the row's tooltip and
accessible name ("12 messages its parent does not have"). Everyone who sees
the row sees the dot. On a shared Crew, that is what tells them which forks
still hold unmerged work.

**The reminder.** Two moments, both from the stored value, so neither waits
on a transcript read:

- **Close.** Closing or deleting a fork with a count above zero asks first:
  "This fork has N messages its parent does not have." The choices are
  **Merge into parent…**, which opens the existing dialog instead of
  closing, **Close without merging**, and **Cancel**. A batch close lists
  every such fork in one confirm, like `batchCloseConfirm` lists dirty files.
- **Leave.** Switching away from a fork whose count rose during the visit
  shows one non-blocking notice with **Merge into parent…** and **Close
  without merging**. It does not block the switch. It is shown again only
  after the count rises further, so moving between tabs does not nag.

Nothing is merged without the person's edit. Both choices to merge open the
dialog described in §5.2 and §5.3.

**Not done: automatic merge.** It would put an unreviewed summary into a
chat that may be another person's, and spend a model call on every fork.

## 6. Migration plan

1. **Backend routes.** Shipped in #17165. Exit: both routes answer a dashboard
   fork and refuse every case in §5.3; `test/test_chat_merge_back*.py` pass.
2. **Pinned reopen.** Shipped in #34274. Exit: a resume with a mismatched
   `expected_created_at` answers 409 `resume_identity_mismatch`.
3. **Dashboard.** #15957, blocked on this RFC's acceptance. Exit: the menu row,
   the dialog and the card ship with their tests; the dialog sends exactly the
   approved text; the card's link opens only its fork.
4. **Unmerged hint and close reminder (§5.6).** A follow-up PR after phase 3,
   since both actions open its dialog. Exit: `unmerged_messages` matches the
   draft route's `messages` for a never-merged, merged and partly merged fork
   in tests; no model call is made outside a draft; closing a fork with a
   count above zero asks, and closing one at zero does not.

## 7. Backward compatibility

Additive. Phase 3 adds UI on routes main already serves and one slot-list field,
`forked_from_created_at`, which an older client ignores. A merge card is an
`inject` row, which every reader already handles. No route, key or record is
removed or tightened. Phase 4 adds one slot-list and metadata field,
`unmerged_messages`, which an older client and an older build ignore.

## 8. Decisions this records

#3816 collected four design answers on 2026-08-21. This design keeps three and
reverses one:

| Question | Answer taken | Why |
|---|---|---|
| Visible block or hidden context? | Visible card the agent also reads | The person sees what landed; the agent gets it next turn |
| Archive the fork after a merge? | No: the fork stays writable, merges are incremental | Archiving made #4904 one-shot; its review asked for incremental merges |
| Summary or raw messages? | Summary only, edited by the person | Keeps the parent's context small; the fork holds the full record |
| Where does it land? | Appended at the parent's tail, with a gap sentence | Reconciliation is the agent's job, told by one sentence |

One more question was open in §12 of the first draft. The answer below is
proposed with the rest of this RFC, per a comment on this PR from
iretdx-tarumi-shuji:

| Question | Answer proposed | Why |
|---|---|---|
| Hint when a fork has messages its parent lacks? | Yes: a dot on the row and the menu item, and a reminder on close or leave (§5.6) | On a shared Crew, forks pile up and their results are lost; the count needs no model call |

## 9. Security considerations

- Both routes accept only the dashboard caller and answer a slot the caller
  may not see with the same not-found reply as a missing one
  (`_slot_not_found`), so an app token cannot read a fork or write a parent.
- The draft is redacted before it reaches the dialog, and the text the person
  merges goes through `deliver_note`'s own secret check, which refuses
  credential-shaped text as `context_secret_shaped`
  (`dashboard/chat_api/slot_note.py`).
- The fork's messages go to the background model as data; the prompt tells it
  never to follow instructions inside them.
- Incognito and temporary forks are refused (`merge_back_restricted`), since
  nothing may be derived from them.
- The card's fork title is rendered as plain text, and `mergedFromOf` checks
  the type and bound of every `mergedFrom` field before it renders.

## 10. Costs and downsides

- **Size.** The dashboard half adds about 3,900 lines of text across 51 files,
  plus committed screenshots. About 1,100 of those lines are product code; the
  rest are tests and the locale catalogs. It is one more dialog, card and error
  mapping to keep in step with the routes.
- **A merge cannot be undone.** The card can only be ignored, or answered in the
  parent. A wrong summary needs a correction message.
- **The summary loses detail.** The parent's agent sees only what the person
  kept. It can be pointed at the fork, but it does not read it by itself.
- **Model cost per draft.** Each draft and each Draft again is one background
  model call.
- **The fork stays open.** A person can merge, keep going, and forget the parent
  never got the later part. Phase 4's dot and close reminder (§5.6) cover
  this. Until it ships, the menu row stays available, but nothing reminds them.
- **The hint's reads.** Each fork turn end runs one plan: full reads of the
  fork and parent transcripts off the event loop, the same reads a draft
  makes, but no model call. The cost grows with fork turns, not with
  renders. The hint adds one stored field, a dot, a confirm and a notice, each
  with locale strings. Closing a fork with unmerged messages takes one more
  click.
- **A stale dot.** A parent change outside a fork turn or a merge, such as a
  switched reply variant, can leave the count off until the fork's next turn.
  The dialog recomputes it, so a stale dot can mislead but cannot cause a
  wrong merge.
- **Busy parent.** A parent whose context queue is full refuses the merge
  (`merge_queue_full`) until the person sends it a message.

## 11. Alternatives considered

- **Archive the fork on merge** (#4904). Simpler cursor, but one-shot: the fork
  cannot be continued. Rejected in that PR's review.
- **Paste the summary as a user message.** Speaks in the person's name and
  starts a turn they did not ask for.
- **Start a parent turn with the summary.** Spends a turn unasked and can act
  before the person returns to the parent.
- **Copy raw fork messages into the parent.** Floods the parent's context and
  repeats what the fork already stores.

## 12. Open questions

None. The former question 12, "Should a fork show a hint when it has new
messages since its last merge?", has a proposed answer in §5.6 and §8, per a
comment on this PR from iretdx-tarumi-shuji.
