# A title-only session card keeps its popped-out, incognito or temporary, released and pinned marks

Summary: A title-only session card also keeps the popped-out, incognito or temporary, process-released and pinned marks on its title line, with the full card's glyphs and words, after the marks it already keeps, so they are the first to be cut on a short line; supersedes the 2026-11-29 title-only entry in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30
Supersedes: 2026-11-29-a-session-card-can-show-only-its-title.md (in part: the list of marks a title-only card keeps after its title)

## Decision

On a title-only session card, the popped-out, incognito or temporary,
process-released and pinned marks stay on the title line, with the glyph and the
words the full card uses, as the mute mark already does; they come after the
marks a title-only card already keeps, so where the line is short they are the
first to be cut and a mark for something that needs the person stays whole. Full
cards and History cards are unchanged.

## Why

- With title-only cards on, a pinned, incognito or temporary, popped-out or
  released session looked like an ordinary one, because these marks rode only on
  the agent and metadata lines the setting hides.
- The 2026-11-29 entry lists the marks a title-only card keeps; this adds four to
  that list and changes nothing else in it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/29862#issuecomment-7281364305 --
  the maintainer's decision on the marks, their order, and that the pull request
  for the issue carries an entry superseding the title-only cards decision in part.
- https://github.com/kirodotdev/KiroCrew/issues/29862 -- the request.
