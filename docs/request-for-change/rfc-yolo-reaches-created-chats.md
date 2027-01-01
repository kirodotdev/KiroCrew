---
title: A chat's YOLO also reaches the chats it created
summary: "A chat's own YOLO also reaches the chats it created"
status: accepted
author: buluoray
created: 2026-12-28
last-audited: 2026-12-28
audited-at: f0d69c29f1
doc-pr: null
implementation-prs: [60971]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: A chat's YOLO also reaches the chats it created

- Status: `accepted`. bolichen97 accepted the scope change on 2026-12-27; the
  [decision entry](../decisions/2026-12-27-a-chats-yolo-also-reaches-the-chats-it-creates-or-forks.md)
  records it.

## The scope change

[The 2026-12-15 decision](../decisions/2026-12-15-yolo-lives-in-settings-and-applies-to-the-whole-gateway-or-per-chat.md)
says a per-chat YOLO pick "turns on YOLO for that chat only, reaching its
sub-agents and background turns and never a cron, a channel or an app". This RFC
widens "that chat only" to that chat and the chats its agent created, and theirs.
The rest of the decision stands.

## Problem

The owner turns YOLO on in a chat, usually a Bot's. That chat creates background
chats with `session_create`. A created chat copies the creator's Trust at birth
and never its YOLO, and a Bot's own worker takes its Profile's mode. So the
background chat stops on an approval card while the owner believes YOLO is on.

## Design

- When an agent's `session_create` or `session_fork` succeeds, the gateway notes on
  the new chat, in memory, which chat asked. The note names that chat itself, not
  its name, and nothing about it is saved.
- Nothing is copied. A created chat with no grant of its own reads its creator's
  live grant on every check (`chat_yolo`, `yolo_lineage`). Turning YOLO off, its
  timer running out and a policy deny reach the created chats at once, and there
  is no second timer.
- The note is written only for a running turn that follows the creator's mode,
  sends as the crew and holds no teammate's words, only for the chat's own agent
  (not a sub-agent or a workflow step), and only if that same turn is
  still running when the chat is handed over (a ready worker included). A card's,
  an app's, a channel's or another person's turn notes nothing.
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
with no YOLO above it creates chats with no YOLO. An agent cannot write the note
for a chat it did not create, and cannot make its own chat a child of another.

## Limits

- A restart drops the note: chats created before it ask again, while the creator
  keeps its own YOLO. So do chats created before this ships.
- Closing or deleting the creator chat ends the reach, also when a new chat takes
  its name.

## Alternatives

- Copy the grant at creation: turning YOLO off would have to find every copy, and
  each copy would run its own timer.
- Point people at whole-gateway YOLO: it reaches every chat, far more than asked.
