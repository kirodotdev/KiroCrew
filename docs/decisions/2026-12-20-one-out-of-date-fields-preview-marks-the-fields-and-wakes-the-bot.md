# One out-of-date fields preview marks the fields and wakes the Bot

Summary: The `dashboard_stale_fields` Feature Preview both marks a Bot's out-of-date Dashboard fields and wakes the Bot to rewrite them; there is no separate `dashboard_stale_wake` switch, its card says it uses model credits, and a saved `dashboard_stale_wake` value is ignored.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

The `dashboard_stale_fields` Feature Preview both marks a Bot's out-of-date Dashboard
fields and wakes the Bot with a short turn to rewrite them; there is no separate
`dashboard_stale_wake` switch, its card says it uses model credits, and a saved
`dashboard_stale_wake` value is ignored.

## Why

- The maintainer ruled that the mark and the wake are one feature, so they get one
  switch.
- A wake starts a model turn, so the one card says it uses credits.

## Evidence

- The maintainer's ruling, restated on the pull request that adds this entry:
  https://github.com/kirodotdev/KiroCrew/pull/56413#issuecomment-7900524377
- Issue: https://github.com/kirodotdev/KiroCrew/issues/56366
