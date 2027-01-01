# A Bot's memory card names a lesson by its memory key

Summary: A Bot lists its own lessons with `memory_list` (kind `directive`) and proposes deletes and rule edits on its `crewmate.memory` card by each lesson's existing `lesson.*` memory key, the id the Memory page's edit routes select one lesson by; no new id is stored, no lesson is backfilled, and `learn_remove` / `learn_update` are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

A Bot lists its own lessons with `memory_list` (kind `directive`) and proposes deletes and text edits on its `crewmate.memory` card by each lesson's existing memory key (`lesson.<hash>`), the id the Memory page's own edit routes select one lesson by, so no new id is stored and no existing lesson is backfilled; `learn_remove` and `learn_update` stay as they are.

## Why

- The request is to name exactly one lesson, never several by a matching substring, and to change nothing without the user's Apply on the card.
- The memory key already names one lesson exactly, and an edit through the Memory page's routes keeps it, so a second id would add a stored field and a backfill without naming anything more precisely.
- A lesson in the memory store already has an exact identity, its `lesson.*` key, as the bulk forget decision of 2026-11-28 also rests on.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42795#issuecomment-7251490006 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/42795 -- the request.
