---
title: A chat suggests a set of its memories to another bot on a card
summary: "Nothing on main. Part of [#42180](https://github.com/kirodotdev/KiroCrew/issues/42180). Describes [#47132](https://github.com/kirodotdev/KiroCrew/pull/47132), read at `b61551512e`, on the memory copy job [#45914](https://github.com/kirodotdev/KiroCrew/pull/45914) merged into main: a chat raises a `memory.send` card listing its memories for another bot, the person unticks rows and presses Send, the ticked rows are deep-copied, and the receiving bot is told once who sent how many, with no memory text."
status: in-progress
author: buluoray, with kirocrew-worker
created: 2026-12-05
last-audited: 2026-12-05
audited-at: b61551512e
doc-pr: 47703
implementation-prs: [47132]
tracking-issues: [42180]
supersedes: []
superseded-by: []
---

# RFC: A chat suggests a set of its memories to another bot

- Status: in-progress. It is on main:
  [#47132](https://github.com/kirodotdev/KiroCrew/pull/47132) builds it, on the
  memory copy job that [#45914](https://github.com/kirodotdev/KiroCrew/pull/45914)
  merged into main (`src/kiro_crew/change_card_memory_send.py`).
- Code read at `b61551512e`, the head of #47132. Where this document and the code
  differ, the code wins.

## 1. Summary

A person asks a bot: "send the pitfalls you learned building X to Writer". The bot
finds the memories that fit, and raises one card in its own chat that lists them.
The person reads each row, unticks what should not go, and presses Send. Only then
are the ticked rows copied into Writer's memory. Writer gets one line in its chat,
and one block at its next turn, that says who sent how many. Neither carries any
memory text.

## 2. Why

Today only the person can copy memories between bots, by hand on the Memory page
(#45914). The bot that knows which rows fit cannot hand them over, so the person
repeats its search, and the receiving bot is never told that memories arrived.

## 3. What the person sees

- **The card**, in the sending chat. Title "Send 12 memories to Writer". One ticked
  row per memory, grouped by kind, with the heading the Memory page uses (Fact,
  Experience, "Lesson · Writer follows it"). Each row shows its text as the Memory
  page shows it (redacted, first 240 characters; a lesson with its NOT clause and
  scope) and the bot's reason. The list scrolls and fades at its bottom edge while
  more is below, never over the checkboxes.
- **Under the title**, one line: "After Send, Undo on this card takes them back."
- **Unticking** a row previews the card again without it. The last ticked row
  cannot be unticked: Decline is how to send nothing.
- **Send** starts the copy. The card then says what was sent ("Sent 12 to
  Writer", with "3 already there" when so) and offers the copy's own Undo.
- **The same copy** shows on Writer's Memory page as any copy does, with its
  progress and Undo (#45914).

## 4. The card

- The agent calls `propose_change(kind="memory.send", params={to, items})`. `to` is
  a bot of this person; each item names a fact or lesson by key or an experience by
  id, with an optional reason.
- The gateway sets `source`, `sender` and a `nonce` itself and refuses a caller
  that names them. A bot's own chat sends from that bot's memory. An ordinary chat
  on Global memory sends from Global. A worker, an incognito or temporary chat, or
  a chat on another store is refused.
- The target is the store the named bot's configuration binds. It must be that
  bot's own V2 store, never Global, never the source. This is checked before
  anything opens.
- The card's snapshot keeps each row's revision and the target's copy epoch. A row
  edited, or a store restored, since the card was shown refuses Send.
- Only the host owner may press Send. A Shared Crew teammate passes the owner gate
  of the dashboard but not this one.
- Send is one step: `POST /api/memory/copy-jobs/start` with the ticked rows and an
  action id the server derives from the card id. The copy is the same deep copy,
  duplicate rule and Undo as a page copy.

## 5. What the receiving bot gets

- Start writes `(card, to, sender)` beside the job in the same transaction.
- When the job ends, the scheduler appends one `memory_received` row to the
  receiving bot's chat ("12 memories arrived here from Coder.", "3 were already
  here.") and queues a `[MEMORY RECEIVED]` block for its next turn.
- Both carry the sender's name (defused to one line) and counts only, never memory
  text. The bot is not woken; it reads the block at its next turn.
- A copied memory is recalled as any memory is today: as reference data. A copied
  lesson is a lesson in the receiver's store, so the receiver follows it as a rule.
  That is why the card heads lesson rows "Lesson · Writer follows it".

## 6. Lesson ids for ordinary chats

`memory_recall` already gives a fact's `key` and an experience's `id`. `learn_list`
ends each lesson with `(id lesson.<hash>)` so an ordinary chat can name a lesson
too. An id the source store cannot resolve refuses the card with a reason the
agent reads; nothing is guessed.

## 7. Limits

- An edit in the moment between Send and the copy step is copied as edited.
- An unticked row that was edited still refuses Send, because the snapshot covers
  the whole card.
- The receiver is told at most once. If its chat is closed when the copy ends, the
  chat row is lost; the next-turn block still reaches the bot unless the gateway
  restarts first.
- An Undo after the notice posts no second notice.
- A Shared Crew teammate cannot send for the owner.

## 8. Alternatives

- **A dedicated `suggest_memories` tool and route.** Same card, raised by its own
  tool, like `request_server`. Not chosen: one more tool and route for what
  `propose_change` already does, and agents already learn cards from
  `list_change_kinds`.
- **Copy without a card.** Not chosen: no path an agent can reach may write another
  bot's memory without the person's press.
- **A live link instead of a copy.** Not chosen: every copy of a memory is a deep
  copy; an edit on one side never changes the other.
