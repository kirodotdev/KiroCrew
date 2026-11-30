# A title-only session card keeps the full card's popped-out, incognito or temporary, released and pinned marks

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30
Supersedes: 2026-11-29-a-session-card-can-show-only-its-title.md (in part: the marks a title-only card keeps)

## Decision

A title-only session card also keeps, on its title line, the popped-out,
incognito or temporary, process-released and pinned marks the full card shows,
with the full card's glyph and words; they come after every mark the 2026-11-29
entry keeps, so where the line is short they are cut first. Every other rule of
the 2026-11-29 entry stands, and full cards and History cards are unchanged.

## Why

- With these marks hidden, a pinned, incognito or temporary, popped-out or
  released session reads as an ordinary one; the mute mark already stays on the
  title line for the same reason.
- Last on the line, they never cut a mark for something that needs the person.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/29862#issuecomment-7281364305 --
  the maintainer's ruling on these marks and their place.
- https://github.com/kirodotdev/KiroCrew/issues/29862 -- the request.
- https://github.com/kirodotdev/KiroCrew/pull/44381 -- the title-only cards this
  adds to.
