# The canvas pen keeps its strokes in an added top-level list

Summary: The canvas pen is built as its issue describes, and its strokes are saved in an added top-level `strokes` list beside `freeLines`, so a board without strokes saves exactly as it did before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision

The canvas pen is built as its issue describes, and its strokes are saved in an
added top-level list beside `freeLines`, so a board without strokes saves
exactly as it did before.

## Why

- JSON Canvas has no object for a stroke, and other readers already skip a
  top-level field they do not know, as they do `freeLines`.
- A board with no stroke has no such field, so every existing board saves
  byte for byte as before.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43235#issuecomment-7545307751 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/43235 -- the issue.
