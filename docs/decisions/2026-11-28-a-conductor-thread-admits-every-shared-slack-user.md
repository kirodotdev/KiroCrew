# A Conductor thread admits every shared Slack user

Summary: A Slack thread is open to every shared user (`slack.shared_access`), whether a Conductor runs it or a Bot answers it; a code channel, a Channel Conductor and the owner's controls in the thread are unchanged.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-11-28

## Decision

A Slack thread is open to every shared user (`slack.shared_access`), whether a
Conductor runs it or a Bot answers it: their message reaches that thread's chat and
runs as their own turn, whoever started the thread.

## Why

- The maintainer said so, about a shared user's message that a Conductor thread he
  had started dropped as "code channel is owner-only": "This is definitely wrong, the
  slack thread shall be available for all allowed users, no matter if it is the
  conductor mode or being handed by a bot or multiple bots. This is an overkill
  protection, send the PR to fix it".
- A shared user could already start a Conductor thread and write in it as its opener
  (pull request 42275), and could already write in a thread joined to a Bot's chat.
  Only a Conductor thread someone else started dropped them.
- It reverses section 4 ("Shared users ... refused, as in a code channel") and
  limit 1 of section 8 ("Owner only") of
  `docs/request-for-change/rfc-slack-thread-conductor.md`, amended with this entry.
- Known and kept: once the owner puts a Conductor thread on Trust, a shared user's
  turn in it runs without asking. A Bot thread and a thread linked to a dashboard chat
  already behave so, because a dashboard chat's Trust is per chat, not per sender. A
  shared user cannot turn Trust on.
- Not part of this decision, and unchanged: a code channel, a Channel Conductor
  (`!channel conductor on`), the owner's controls in a Conductor thread (Trust, the
  approval and agent pickers, worker cards), and `!stop` there, which stays the
  owner's and the thread starter's.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44128 -- the issue that states the
  ask and quotes the ruling, filed from the maintainer's account by his agent on his
  order.
- https://github.com/kirodotdev/KiroCrew/pull/44175 -- the pull request that adds this
  entry and makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/42275 -- the earlier change that let a
  shared user start a Conductor thread.
