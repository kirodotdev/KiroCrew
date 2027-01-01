# An app learns the settled automatic title of a session its New-menu row created only through a hook it was granted

Summary: An app learns the automatic title of a session its `contributes.sessionCreateItems` row created only through the optional `backend.hooks.on_session_title_ready` hook, called at most once, redacted, after the first turn's titling has finished, and only when the person approved `session_title_ready` in its `permissions.events`.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-06

## Decision

An app that contributes a `contributes.sessionCreateItems` row learns the automatic title of a session that row created only through the optional backend hook `backend.hooks.on_session_title_ready`, called at most once with `{item_id, project_dir, title}` and the title redacted, carrying the title that stands once the first turn's titling (the first title and its immediate refresh of a link-only or fallback title) has finished, and only when the person approved the app for it by listing `session_title_ready` in its `permissions.events`; the gateway posts the title to no endpoint of the row, and a session renamed or regenerated first is never sent.

## Why

- The title can quote the start of the person's first message, so it is redacted for the app and needs its own narrow grant rather than access to every session.
- The existing hook path already refuses disabled or removed apps and never delays the session or its title.
- A one-time marker saved with the session makes the call happen at most once, also across a restart.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/48304#issuecomment-7467373667 -- the maintainer's decision, on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/48304 -- the issue.
