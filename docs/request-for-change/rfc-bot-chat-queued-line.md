---
title: The queued line, with Cancel and Start now, in a Bot's chat
summary: "Accepted 2026-12-29 by maintainer bolichen97 in [the decision on #62079](https://github.com/kirodotdev/KiroCrew/pull/62079#issuecomment-8208515069). On main from [#62065](https://github.com/kirodotdev/KiroCrew/pull/62065) (`fe944957681a`). Answers [#61294](https://github.com/kirodotdev/KiroCrew/issues/61294) for a Bot's chat. Verified at `3059262bbe`: only `UserMessage.tsx` mounts `QueuedSendLabel`, and the Bot chat's `ChatFooter` draws nothing while `admission_queued` holds its turn. Proposes the same queued line, with Cancel and Start now, in the Bot chat column, its row picked by a hook both chats share, the cost as visible text, buttons named by their text, and no agent hand-off from its notices. Extends [rfc-start-queued-turn-now.md](rfc-start-queued-turn-now.md)."
status: implemented
author: rnoack1
created: 2026-12-29
last-audited: 2026-12-29
audited-at: 3059262bbe
doc-pr: 62079
implementation-prs: [62065]
tracking-issues: [61294]
supersedes: []
superseded-by: []
---

# RFC: The queued line, with Cancel and Start now, in a Bot's chat

- Status: `implemented`. Accepted on 2026-12-29 by maintainer bolichen97, as the design reads at `a88b5a134b`, in [the decision on #62079](https://github.com/kirodotdev/KiroCrew/pull/62079#issuecomment-8208515069). On main from [#62065](https://github.com/kirodotdev/KiroCrew/pull/62065) (`fe944957681a`). `website/AGENTS.md` asks for an accepted RFC and a maintainer's approval before anything is added to the Bot chat page.
- Tracking issue: [#61294](https://github.com/kirodotdev/KiroCrew/issues/61294)
- Implementation: [#62065](https://github.com/kirodotdev/KiroCrew/pull/62065), open. It sits on [#61301](https://github.com/kirodotdev/KiroCrew/pull/61301), which fixes which row carries the line.

This extends [rfc-start-queued-turn-now.md](rfc-start-queued-turn-now.md), which is accepted and implemented. That document places Start now on the sidebar row and on the Sessions chat's queued line only. It is not edited here.

## Problem

When fair admission holds a Bot's chat turn, the Bot chat shows no sign of it. Its owner cannot cancel the turn or start it early from there. They have to find the same session in the Sessions chat.

## Current behavior

Verified at `3059262bbe`:

1. Only the Sessions chat draws the queued line. `QueuedSendLabel` (`website/src/pages/chat/shared-crew/QueuedSendLabel.tsx`) is mounted only by `UserMessage.tsx`, and the Bot chat (`ChatPane.tsx`, `ChatPaneTranscript.tsx`) does not render it.
2. In the Bot chat, `ChatFooter` gets `admissionQueued` from the slot row and then draws nothing while the turn waits (`ChatFooter.tsx`, the early `return null`). So the chat shows neither Working nor Queued.
3. On the Sessions chat's line, Start now's cost sits behind an `InfoTip` (`sharedCrew.start_now_cost`). The Cancel and Start now buttons set an `aria-label` that differs from their visible text.

## Decision

A Bot's chat draws the same queued line the Sessions chat draws, under the same row.

| Part | What the Bot chat does |
|---|---|
| Row | Picked by one shared hook, `useQueuedLabel`, which both chats call. A turn waiting on a row the Bot chat hides (a drained notification) gets no line. A send the gateway has not echoed yet (`meta.optimistic`) and a parked-message bubble (`meta.queuedBubble`) never take the line. |
| Controls | Queued, Cancel and Start now, owner-only as today (`useOwnerOnlyAction('start_now.use')`). Same requests, same server rules. |
| Cost | Shown as one short line under the buttons and no wider than them (`sharedCrew.start_now_cost`): "Runs your message now, ahead of the limit. Other waiting messages keep their place." When the capacity read's `start_now` shows every early start in use, that line reads instead the text a refused press shows (`sharedCrew.start_now_limit`): "Two messages already started early. Try again when one ends. Until then, Start now is refused." The button stays pressable but is dimmed and marked `aria-disabled`, so it reads as unavailable; a press is still refused with `start_now_limit`, so the reason reads the same before and after the press. Review on #62065 replaced the accepted free-count line (`start_now_free`, "{{free}} of {{max}} early starts left") with this line on purpose. No line names one limit, since either the personal or the Crew limit can hold the turn. The longer detail stays only in the sidebar row's tooltip (`sharedCrew.start_now_detail`): "Runs this turn over the limit it waits on, using one early start. Other queued turns keep their place. Up to two can start early at once." |
| Started | Once the turn leaves the queue, the line goes away and nothing takes its place. Review on #62065 cut a "Started" status that read until the run ended: it rode along with no defect behind it. |
| Names | Cancel and Start now set no `aria-label`, so each is named by its visible text. |
| Errors | Notices on this line offer no "Ask the agent" hand-off, since leaving the page drops a staged quote. The line reports a failed capabilities read itself, since this pane has no `SessionCollabStrip`. |

The Sessions chat changes the same way. The visible cost text, the reworded strings and the removed `aria-label` all land in the shared `QueuedSendLabel` and `StartNowButton`, which both chats render.

The reason is that a Bot chat is where its owner talks to the Bot. A hidden wait there looks like a stuck Bot, and the only way to act on it is a second page.

## Not decided here

- Any change to fair admission, the queue, or what Start now and Cancel do on the server.
- Which row carries the line. [#61301](https://github.com/kirodotdev/KiroCrew/pull/61301) fixes that for both chats.
- Showing the line to a teammate, or anywhere other than the Bot chat column.
