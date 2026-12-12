# Ukrainian ships as a dashboard language

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

Ukrainian (`uk`) ships as a dashboard UI language and as a choice for the
chat's preferred reply language. The language picker shows it by its own name,
"Українська", placed by global speaker count after Italian. Its catalog comes
from the repository's translation pipeline: machine-translated, then checked by
automated back-translation on the settings, sign-in, confirmation and approval
screens. It is not a human translation, and the pull request that ships it says
so. This decision is also the design and UI-placement sign-off for that change.

## Why

- The issue asks for Ukrainian as a dashboard UI language option.
- A left-to-right language is the data change the dashboard's language layer
  is built for: a catalog, a registry entry and the lists that mirror it, with
  no component or layout change.
- English and every other shipped language stay as they are.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/51351#issuecomment-7640405022 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/51351 -- the issue.
