# A Bot's running background tasks sit in its Sessions list, and its chat draws no Background tasks bar

Summary: A Bot's running background tasks go into the Sessions list of its profile, and the Bot's chat no longer shows the Background tasks bar above its composer (supersedes the 2026-12-21 entry that put the bar in a Bot's chat).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2027-01-01
Supersedes: 2026-12-21-a-bots-chat-draws-the-background-tasks-bar.md

## Decision

A Bot's running background tasks go into the Sessions list of its profile, and the Bot's chat no longer shows the Background tasks bar.

## Why

In Zezhen's words: "the bar takes space in the chat and does not look good there, and the Sessions list is already where the Bot's work is shown."

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63784#pullrequestreview-6587381703 -- Zezhen's statement: "I decided this on 2027-01-01: a Bot's running background tasks go into the Sessions list of its profile, and the Bot's chat no longer shows the Background tasks bar. This replaces docs/decisions/2026-12-21-a-bots-chat-draws-the-background-tasks-bar.md."
- https://github.com/kirodotdev/KiroCrew/issues/63781 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/63782 -- the change, with before and after pictures.
