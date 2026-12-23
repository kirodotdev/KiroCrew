# A Shared Crew teammate's Set all chats press in a session reaches every chat the owner's press does

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-23
Supersedes: 2026-12-22-shared-crew-teammates-get-the-owners-permission-settings.md (in part: "a Bot's chats keep exactly what they have today", for a teammate's Set all chats press only)

## Decision

When an admitted Shared Crew teammate presses Set all chats (or turns on Apply to open chats) in a session, it changes the approval mode of every chat the owner's press changes, a session a Bot opened on another template included, and nothing the owner's press leaves alone.

## What this means

- The owner's press and a teammate's press reach the same chats. A Bot's own chat whose Profile sets its mode, and app, scheduled, channel and Slack chats, stay out for both.
- A session a Bot opened on another template (a Bot's worker that does not follow its Profile) is reached by a teammate's press, as it already is by the owner's.
- A teammate's own pick inside a Bot's chat is unchanged: it stays a teammate's, as the 2026-12-22 entry says.

## Why

- The maintainer's ruling on #57083: a teammate's Set all chats press inside a session changes the approval mode of every chat on the owner's machine, the same as when the owner presses it, not only the teammate's own sessions.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57083#issuecomment-8011572343
