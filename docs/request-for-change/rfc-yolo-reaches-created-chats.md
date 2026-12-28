---
title: A chat's YOLO also reaches the chats it created
status: draft
author: buluoray
created: 2026-12-28
last-audited: 2026-12-28
audited-at: f0d69c29f1
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: A chat's YOLO also reaches the chats it created

- Status: `draft`. It changes a recorded maintainer decision, so it does not
  merge until bolichen97 rules on it.

## The scope change

[The 2026-12-15 decision](../decisions/2026-12-15-yolo-lives-in-settings-and-applies-to-the-whole-gateway-or-per-chat.md)
says a per-chat YOLO pick "turns on YOLO for that chat only, reaching its
sub-agents and background turns and never a cron, a channel or an app". This RFC
widens "that chat only" to that chat and the chats its agent created, and theirs.
The rest of the decision stands. A maintainer's yes is recorded as a new
superseding entry before this merges.

## Problem

The owner turns YOLO on in a chat, usually a Bot's. That chat creates background
chats with `session_create`. A created chat copies the creator's Trust at birth
and never its YOLO, and a Bot's own worker takes its Profile's mode. So the
background chat stops on an approval card while the owner believes YOLO is on.

## Design

- The gateway records `created chat -> creator chat` at `session_create` and
  `session_fork`, in the signed per-chat YOLO record that agents cannot write.
- Nothing is copied. A created chat with no grant of its own reads its creator's
  live grant on every check (`chat_yolo`, `yolo_lineage`). Turning YOLO off, its
  timer running out and a policy deny reach the created chats at once, and there
  is no second timer.
- The record is written only from a running turn that follows the creator's mode
  and sends as the crew. A card's, an app's, a channel's or another person's turn
  records nothing.
- A created chat takes nothing when it is an app's, a cron's, unattended or bound
  to a channel, when someone under the Shared Crew preview may steer it, or when
  the owner picked a mode in it. The walk up stops there, so chats below it take
  nothing through it either.
- A Bot's own worker is included over its Profile mode, only while the creator's
  YOLO is live. This is the reported case.
- Turning YOLO on also answers the cards already waiting in the created chats.
- What YOLO answers does not change. The class held for a person, pinned rules,
  self-protection and the per-turn refusals apply as before.

## Why an agent gains nothing

The only source of a grant is the owner's own pick on a chat. An agent in a chat
with no YOLO above it creates chats with no YOLO. An agent cannot record an edge
for a chat it did not create, and cannot make its own chat a child of another.

## Limits

- Chats created before this ships have no record and keep asking.
- Closing the creator chat ends the reach, because its grant is no longer read
  through a chat that is not open.
- An edge outlives the chats it names. A deleted chat whose name the owner gives
  to a new chat would lend that chat's YOLO to the old chat's created chats.
- At most 1000 edges are kept, oldest dropped first. A dropped edge asks.
- A downgrade rewrites the record without the edges, so the chats ask again.

## Alternatives

- Copy the grant at creation: turning YOLO off would have to find every copy, and
  each copy would run its own timer.
- Point people at whole-gateway YOLO: it reaches every chat, far more than asked.
