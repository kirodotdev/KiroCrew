# A sub-agent effort its own process would drop starts no runtime of its own

Summary: A sub-agent run whose per-call or Subagent Effort level its own process would not apply, because the model it resolves to or the harness that process would start on takes no effort level, starts where the same run without the level would; a level that is applied, or only known at session start, and a gateway-wide default effort keep the dedicated start.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

A sub-agent run whose per-call or Subagent Effort level would not be applied
on a process of its own, because the model it resolves to or the harness that
process would start on takes no effort level, starts where the same run
without the level would; a level that is applied, or only known at session
start, and a gateway-wide default effort keep the dedicated start.

## Why

- The dedicated start exists to apply the level, and a dropped level makes it
  cost a process and its servers for nothing.
- The gateway already reports the drop for the same run, so placement and the
  report no longer disagree.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53175
- https://github.com/kirodotdev/KiroCrew/issues/53175#issuecomment-7735628124
