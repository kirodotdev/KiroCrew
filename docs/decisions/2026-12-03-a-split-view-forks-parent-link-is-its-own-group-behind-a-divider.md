# A Split View fork's parent link is its own group behind a divider in the pane's title row

Summary: In a Split View pane, the fork's `↳ <parent>` tag opens the parent, and when it is a link it sits in its own group behind a thin divider in the pane's title row; a plain tag, for a parent the pane cannot open, stays as it is.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

In a Split View pane, the fork's `↳ <parent>` tag opens the parent, and when it
is a link it sits in its own group behind a thin divider in the pane's title
row; a plain tag, for a parent the pane cannot open, stays as it is.

## Why

- Issue #26341 asks the fork's `↳ <parent>` tag to open the parent when the
  parent is still listed.
- `max-two-buttons-per-row` caps one visual group at two buttons and exempts a
  separated region.
- The title control's group already holds rename and auto-title, so the link
  cannot join it.
- The divider makes the link its own group, as the 2026-12-02 composer project
  chip entry does. A plain tag is not a button and is unchanged.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/26341#issuecomment-7391538786 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/26341 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/46540 -- the fork-point marker
  and the pane's parent link.
