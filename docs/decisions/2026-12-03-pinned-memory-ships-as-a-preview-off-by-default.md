# Pinned memory pins existing memories to a chat, ships as a preview, off by default, and a person turns it on in Settings -> Memory

Summary: Superseded, for the default only, by the 2026-12-18 pinned-memory-on-by-default entry. Pinned memory, which pins existing memories of a chat's own store by kind and id (list, pin, unpin, remember_and_pin) and re-reads and sends them after every compaction, ships as a preview, off by default; a person turns it on in Settings -> Memory.
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-03

## Decision

Pinned memory (固定记忆 in Chinese) lets a chat keep a few memories that already
exist in its own memory store, sent again after every compaction. A pin names a
memory entry; the chat records only which entries are pinned. It ships as a
preview, off by default, and a person turns it on in Settings -> Memory.

- A chat pins only entries of the store it uses: an ordinary chat pins Global
  memory, a bot's own chat and its workers pin that bot's store.
- The first version serves ordinary chats, bot chats and a bot's work chats. Cron
  chats, chats connected to Slack or another channel, and old-format transcripts
  are refused with a reason; they are left for later.
- An incognito chat may pin, unpin and list existing memories but saves none; a
  temporary chat keeps no pins and is sent none.
- If a pinned memory is edited, what is sent follows the edit. If it is deleted,
  the pin goes away and the chat says so once. A rule that was replaced by a
  newer one is followed to that one once.
- A pin whose project scope does not match, or whose fact has expired, is still
  sent, because a person pinned it by hand; the chat says once when it expired.
- There are no session-only text notes.

## Why

- The maintainer first decided the feature as a session's own set of text notes,
  with the default on, then replaced the default: a preview, off by default.
- He then said what he meant from the start was pinning existing memories by
  id, not session text, and ruled on the store rule and the three cases above.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46328#issuecomment-7366246074 --
  the maintainer's decision on the feature and its name (it said on by default).
- https://github.com/kirodotdev/KiroCrew/issues/46328#issuecomment-7366307084 --
  the maintainer's update that governs the default: a preview, off by default.
- https://github.com/kirodotdev/KiroCrew/issues/46328 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/46364 -- the pull request that
  ships it.
