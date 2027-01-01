# In a session, a new chat a Shared Crew teammate starts opens on the saved new-chat default, as the owner's does

Summary: In a session, a new plain chat an admitted Shared Crew teammate starts opens on the saved new-chat default as the owner's does (Trust or Approve for me included), with their access checked at creation and the start audited under their name; Bots', apps', scheduled and Slack chats keep how they start (supersedes, in part, the 2026-12-22 teammate entry and the 2026-12-12 Trust-start entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23
Supersedes: 2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md (in part: the sentence "That default still starts only a plain chat the machine owner starts"); 2026-12-12-the-owner-may-start-every-new-chat-in-trust.md (in part: "reaches only a plain chat the machine owner starts" and "Shared Crew teammates ... keep how they start", for a teammate's new plain chat in a session)

## Decision

In a session, a new plain chat an admitted Shared Crew teammate starts from the dashboard opens on the saved new-chat default (`dashboard.default_approval_mode`), as the owner's does, with the teammate's access checked when the chat is created and the start recorded under the teammate's own name.

## What this means

- If the saved default is Trust or Approve for me, a teammate's new chat opens in Trust or with Approve for me on, as the owner's does.
- A teammate whose access was revoked gets no start mode: the chat opens on Normal.
- Bots' chats, apps, scheduled chats, Slack and other channel chats, and agent-opened sessions keep how they start.

## Why

- The maintainer's answer on this pull request, verbatim: "yes" and "Bolin's answer to the question above: a new plain chat that an admitted Shared Crew teammate starts should open on the saved new-chat default, as the owner's does."
- The question it answers asked whether, in a session, a new plain chat an admitted teammate starts should open on the saved new-chat default as the owner's does, Trust or Approve for me included, with their access checked at creation and the start recorded under their name.

## Evidence

- Question: https://github.com/kirodotdev/KiroCrew/pull/58008#issuecomment-8011313235
- Answer: https://github.com/kirodotdev/KiroCrew/pull/58008#issuecomment-8013663594
