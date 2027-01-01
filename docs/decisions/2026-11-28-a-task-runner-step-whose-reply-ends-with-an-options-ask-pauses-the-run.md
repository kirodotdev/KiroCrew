# A Task Runner step whose reply ends with an `[OPTIONS:]` ask pauses the run instead of passing

Summary: A Task Runner step whose final reply ends with an `[OPTIONS: ...]` ask goes back to pending with the question shown on it and pauses the run, which is not re-planned (a denied approval's pause included); the steps after it and queued siblings do not start, Resume runs it again after the person edits in the answer, and prose that says a step is blocked is not read.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

A Task Runner step whose final reply ends with a complete `[OPTIONS: ...]` line is not passed: it goes back to pending with its question shown on it and the run pauses, as a denied approval pauses it; the steps after it and any sibling still waiting for a parallel slot do not start, the run is not re-planned around the pause (a denied approval's pause included), and Resume runs the step again once the person has edited it with the answer. A step that only says in prose that it is blocked, incomplete or stopping still passes.

## Why

- No one reads a step's turn live, so an `[OPTIONS:]` ask left in a step's reply was never answered, and the steps after it ran on work that was never done.
- The `[OPTIONS:]` line is the structured signal a step already gives for a choice, read by the one shared parser; matching free text for "blocked" or "I'm stopping here" misfires both ways, so prose is not read.
- Editing the paused step and resuming carries the answer, so a separate needs-input step state with an answer box is not part of this decision.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/41569#issuecomment-7239958730
- Issue: https://github.com/kirodotdev/KiroCrew/issues/41569
- Earlier attempt it builds on: https://github.com/kirodotdev/KiroCrew/pull/41759
