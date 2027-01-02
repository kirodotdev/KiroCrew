# ChatEmbed shows one text notice when the session waits on something only Sessions can show or answer

Summary: `ChatEmbed` shows one text notice above its composer while the session waits on something only Sessions can show or answer (the read's `needs_full_chat`, or an unanswered MCP question during a running turn); no button or link, rows unchanged, applying a change stays owner-only.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

While the session read says `needs_full_chat` (a change card the person can still act on, a live guide offer, or a browser `ask`), or while a turn runs and an MCP server's question in the read has no answer, `ChatEmbed` shows one text notice above its composer that names Sessions, saying the session is waiting on something this view can't show or answer, or, when only an MCP question waits, that the question can't be answered here; the notice has no button or link, every row draws as before, and applying a change stays owner-only.

## Why

- The issue asks that the person can tell the agent is waiting on them. The slot-list flag (#41186) tells a host; the notice tells the person on every host, with no host code.
- For a change card, a guide offer or a browser `ask`, the answer comes from the stores that own these waits, carried on the read the embed already polls, never from transcript rows, which agents can write. An MCP question counts from its own row, the one the embed already draws, and only while its turn runs.
- Text, not a link: the embed never navigates away on its own, because its unsent message and staged files would be lost.
- Sessions does not list a chat that an app keeps out of the session lists, so such an app shows those chats with `ChatPanel`.
- Not decided here: drawing or answering these surfaces inside the embed.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/41058#issuecomment-7244381161
- Issue: https://github.com/kirodotdev/KiroCrew/issues/41058
- The slot-list flag it builds on: https://github.com/kirodotdev/KiroCrew/pull/41186
