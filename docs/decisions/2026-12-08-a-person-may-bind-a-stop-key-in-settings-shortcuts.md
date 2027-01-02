# A person may bind a key that stops the reply, in Settings > Shortcuts

Summary: No key stops the running reply by default and a bare Escape never does; a person may record a key with a modifier for "Stop the reply" in Settings > Shortcuts, which presses the main chat's Stop while a reply runs and is named in the Stop tooltip (supersedes 2026-11-24-escape-in-the-message-box-does-not-stop-the-turn.md).
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-08
Supersedes: 2026-11-24-escape-in-the-message-box-does-not-stop-the-turn.md

## Decision

No key stops the running reply by default, and a bare Escape never does; a
person may record a key with a modifier for "Stop the reply" in Settings >
Shortcuts, which then presses the main chat's Stop button while a reply runs
and is named in the Stop tooltip as "Stop generation (<key>)".

## Why

- A user who relied on Escape-to-stop in 0.13 asked for a key to stop the
  reply again, and proposed a Settings > Shortcuts entry with no default key
  so it cannot collide with Escape.
- The maintainer asked for that entry to be built.
- Escape stays with the side panel and the pickers
  (2026-12-03-a-bare-escape-in-the-message-box-closes-the-open-chat-side-panel.md),
  so the reason the 2026-11-24 entry removed Escape-to-stop still holds.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/49009#issuecomment-7503015702 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/pull/42216 -- the pull request that
  removed Escape-to-stop.
- https://github.com/kirodotdev/KiroCrew/issues/23462 -- the earlier request
  for a rebindable stop key.
