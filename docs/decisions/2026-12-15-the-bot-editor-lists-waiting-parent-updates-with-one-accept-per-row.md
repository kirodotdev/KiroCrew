# The bot editor lists waiting parent updates, with one Accept per row

Summary: A bot built on a shared template lists, in its editor's Abilities section, the template changes still waiting for the owner (new or changed, which fields, never a value), with one Accept per row that saves that row for this bot alone; a row not accepted stays pending.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

A bot built on a shared template shows, in its editor's Abilities section, an
"Updates from <template>" list of the template changes still waiting for the
owner (each one that needs acceptance and has no local override, except a
change Kiro Crew applies itself to a server it keeps current), saying whether
each is new or changed and which fields changed but never a value, with one
Accept per row that confirms, then saves that one row for this bot alone; a row
not accepted stays pending.

## Why

- Crew already holds these changes for the owner to accept, and the editor that
  showed them was retired, so the raw API was the only way to accept one.
- The issue asks for the waiting changes to be listed and accepted, with any
  change not accepted staying pending; this is the smallest control that does
  that.
- The peer-member checklist, bulk accept and the old receipt do not come back,
  and the Approvals pane keeps its auto-approve-only list.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53420#issuecomment-7738725565 --
  the maintainer's ruling and its scope.
- https://github.com/kirodotdev/KiroCrew/issues/53420 -- the issue.
