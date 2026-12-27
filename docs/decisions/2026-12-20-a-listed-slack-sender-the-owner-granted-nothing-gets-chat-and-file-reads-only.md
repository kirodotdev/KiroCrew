# On a Bot connected to Slack through a channel server, a listed sender the owner has granted nothing gets chat and file reads only

Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-20
Supersedes: 2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md

## Decision

The maintainer's words, unchanged: "when a new allowed user has no access granted in recorded rules, let us mark them as no access for operations that can change status, like create PR, but only allow doing basic chat and file read".

On a Bot connected to Slack through a channel server, a live message from a person written in the Bot's `allow_senders` follows the chat's approval settings, as the 2026-12-18 entry says, only when it is the owner's own, or the owner's records grant that person more: the people record names them a Member, or the permission store holds a line for them or for everyone. Every other such message gets chat and file reads only: nothing that changes state (pushing, opening or editing a pull request, writing or deleting files, running a command that writes, sending messages, schedules, sessions), whatever the chat's Trust, a live YOLO grant, an always-allow pattern or a tool the Bot's own spec pre-allows. A record that cannot be read grants nothing. A message from a listed id other than the owner's that the server did not prove live is no proof of a grant either, so it gets the same chat and file reads; one under the owner's own id keeps its untrusted turn, as the 2026-12-18 entry has it.

This narrows a person named in `allow_senders`. Where a `*` there admits everyone in a conversation the Bot lists (2026-12-21), that channel is the grant, for a named person too, and a listed Bot or an app's post under a listed id keeps the chat's approval settings.

Everything else the 2026-12-18 entry records stays as it is.

## Why

- The maintainer's reason, from the request: an allowed user with no access granted in the recorded rules should be able to chat and read files, and no more, so that the owner can start granting others access one person at a time.
- The 2026-12-18 entry let every listed sender's turn use the chat's Trust as the owner does. This entry keeps that for the owner, Members and guests with permission lines, and narrows it for everyone else, so it names that entry on its `Supersedes:` line.

## Evidence

- The maintainer's request in Slack, 2026-12-20 07:56 UTC (message `1797753383.744969`), restated on the pull request that adds this entry.
- `docs/decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md`: the entry this narrows.
