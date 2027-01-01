# A private lesson that nearly copies an older inferred rule is kept, and the rule block shows the newer one

Summary: In a private memory store, a new consolidation lesson at cosine 0.95 or more to a stored rule is retired only when that rule was taught by a person or is newer; a match with an older inferred rule keeps both, and the rule block shows the newer one.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-16

## Decision

In a private memory store, the backfill step of `memory.member_lesson_dedup` retires a new
consolidation lesson that matches a stored one at cosine 0.95 or more only when the stored
rule comes first in the order the rule block's fold visits rules in (a rule a person taught,
or one updated after the new lesson); a match with an older inferred rule keeps both, and the
rule block's fold shows the newer one.

## Why

- With the shipped embedding model, a reversed rule or a changed number scores 0.95 to 0.99
  against the rule it corrects, while a rewording of one rule can score below 0.95, so no
  threshold separates the two and retiring the new lesson kept the rule it corrected.
- The rule block's fold already orders rules by who taught them, then newest first; the
  backfill step now agrees with it about which of two such rules survives.
- The step still retires only a lesson the current consolidation wrote, so turning the flag
  `off` still restores everything it retired.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/54039#issuecomment-7759389154 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/54039 -- the report and its measured pairs.
- https://github.com/kirodotdev/KiroCrew/issues/54041 -- a lesson a person re-taught, retired
  by the same step.
- https://github.com/kirodotdev/KiroCrew/pull/53167 -- the step's default set to `enforce`.
