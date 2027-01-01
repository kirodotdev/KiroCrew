# An app's grant keeps at most 1,000 conversations with no turn in them

Summary: While an app credential's grant keeps 1,000 conversations with no turn in them, `POST /v1/conversations` is 403 `conversation_limit_reached` and writes nothing; a turn in one or a delete makes room, a turn that starts a conversation is not refused, and the machine owner has no such limit.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision

While an app credential's grant keeps 1,000 conversations with no turn in
them, `POST /v1/conversations` answers 403 `permission_error`
`conversation_limit_reached` with no `Retry-After` and writes nothing; a
turn run in one of them, or a delete, makes room. A turn that starts a
conversation is not refused by this limit, and the machine owner has no
such limit.

## Why

- Once apps were served the conversation routes, nothing limited how many
  empty conversations one could make in a loop, each kept 30 days.
- 403 and not 429: only a turn or a delete frees a place, so the retries
  SDKs make on a 429 gain nothing, as for `grant_paused` and
  `comment_limit_reached`.
- Only conversations with no turn count: every one-off turn an app runs
  starts a conversation of its own, and ordinary use must not reach the
  limit.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/49367#issuecomment-7536382704 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/49367 -- the issue that asked
  for the limit, its error and whether the owner gets it.
- https://github.com/kirodotdev/KiroCrew/pull/49378 -- the pull request that
  served the conversation routes to an app credential.
