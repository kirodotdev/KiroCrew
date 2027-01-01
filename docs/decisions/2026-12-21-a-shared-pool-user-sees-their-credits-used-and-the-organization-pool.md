# A credit-sharing user with no personal limit sees their credits used and the organization's pool

Summary: A credit-sharing user with no personal limit (the `999999` value, or `NON_POOLED` with no limit) sees the credits they used with no bar, balance or forecast, the pool's own `POOLED` entry on its own line as the organization's shared pool, and purchased packs as "Additional credits"; every other no-limit answer keeps the notice (supersedes the 2026-11-18 no-limit entry for this case).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-11-18-a-usage-answer-with-no-credit-limit-says-so-instead-of-a-failed-balance-read.md (for this case only)

## Decision

When the Kiro usage service marks the signed-in user's own credit entry as a share of a credit pool with no personal limit (the no-limit value `999999` as its limit, or `dimensionType: NON_POOLED` with no limit), the credit pill, the Kiro Account panel and the chat's `/usage` show the credits that user used this cycle, with no bar, balance or forecast. When the answer also lists the pool's own entry (`dimensionType: POOLED`), it is shown on its own line as the organization's shared pool (used of its limit, or used alone when it has no limit); it is never read as the user's figure or plan. Purchased packs under `overageCredits` show as "Additional credits: X left of Y". Every other answer with no credit limit keeps the 2026-11-18 notice, and the kiro-cli text fallback is unchanged.

## Why

- The maintainer asked for the whole organization pool and the user's own use to both show, with no limit needed.
- The Kiro CLI and the Kiro IDE show these users their credits used and their purchased credits, and `999999` in the user's own entry is the confirmed "no personal limit" value.
- The 2026-11-18 entry refused to read a figure from another pool on a guess. Here the user's figure comes only from the entry the service tags as theirs, and the pool's entry is labelled as the organization's, so neither is shown as the other.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56412#issuecomment-7903458286 -- the maintainer overrides the earlier narrower ruling.
- https://github.com/kirodotdev/KiroCrew/issues/56412#issuecomment-7903601210 -- the maintainer's ruling, recorded with its scope.
- https://github.com/kirodotdev/KiroCrew/issues/56412#issuecomment-7902107822 -- the narrower ruling this replaces.
- `docs/decisions/2026-11-18-a-usage-answer-with-no-credit-limit-says-so-instead-of-a-failed-balance-read.md`: the rule this supersedes for this case.
