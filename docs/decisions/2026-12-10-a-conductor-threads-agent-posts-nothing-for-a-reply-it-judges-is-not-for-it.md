# A Conductor thread's agent posts nothing for a reply it judges is not for it

Summary: In a Slack Conductor thread someone besides the owner has written in, a typed reply that does not @-mention the bot tells the agent to judge who it is for; a turn it ends with `nothing_to_do` posts nothing in the thread, and a message that @-mentions the bot is always answered (supersedes, in part, the 2026-11-16 Heartbeat entry's "every other quiet end keeps its outcome line" for that one turn).
Decided by: Joe Guo (@iamwhatever, maintainer)
Date: 2026-12-10
Supersedes: 2026-11-16-a-bots-heartbeat-wake-sends-only-its-final-reply-to-a-linked-thread.md

## Decision

In a Slack Conductor thread that someone besides the owner has written in, a typed
reply that does not @-mention the bot tells the agent to judge first who it is for;
when the agent ends that turn with `nothing_to_do`, nothing is posted in the thread
(no `_Thinking…_` placeholder, no task stream, no outcome line), and a message that
@-mentions the bot is always answered. This supersedes, in part, the 2026-11-16
entry's "every other quiet end keeps its outcome line" for that one turn; a patrol
wake, a `[Worker report]` turn and a Bot's Heartbeat wake keep the rules they have.

## Why

- Three people discussed a question in a Conductor thread. None of their replies
  mentioned the bot, each reached the conductor as a turn, and it answered every one.
- The maintainer asked for the agent to "judge whether you should respond or not
  before sending information, especially when we are discussing".
- The outcome line exists so that a watched patrol or auto-nudge cycle does not look
  like it never ran. A reply people wrote to each other is not such a cycle, and a
  line posted under it is the reply they asked not to get.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/50880#issuecomment-7604904173 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/50850 -- the request.
