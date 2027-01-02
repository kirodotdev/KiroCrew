# Turkish ships as a dashboard language

Summary: Turkish (`tr`, shown as "Türkçe" between Japanese and Korean) ships as a dashboard UI language and a preferred reply language; its catalog is a machine-translated first pass from the repository's translation pipeline with a targeted review of the settings, sign-in, confirmation and approval screens, and the pull request says so.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-08

## Decision

Turkish (`tr`) ships as a dashboard UI language and as a choice for the chat's
preferred reply language. The language picker shows it by its own name,
"Türkçe", placed by global speaker count between Japanese and Korean. Its
catalog comes from the repository's translation pipeline: a machine-translated
first pass, then a targeted review of the settings, sign-in, confirmation and
approval screens, and the pull request that ships it says so.

## Why

- The issue asks for Turkish as a dashboard UI language option.
- A left-to-right language is the data change the dashboard's language layer
  is built for: a catalog, a registry entry and the lists that mirror it, with
  no component or layout change.
- English and every other shipped language stay as they are.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/49280#issuecomment-7518797249 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/49280 -- the issue.
