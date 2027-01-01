# A refused aws CLI and the Add Crew pre-flight row name every file and folder the ownership check refuses

Summary: For an ownership refusal, the refused `aws` connect message, the `aws CLI` row of `kirocrew cloud doctor` and the Add Crew pre-flight rows for the plugin and the CLI name every file and folder the check refuses, each with its path, the way the plugin's connect message and doctor row already do.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-11

## Decision

For an ownership refusal, the refused `aws` connect message, the `aws CLI` row of
`kirocrew cloud doctor` and the Add Crew pre-flight rows for the plugin and the
CLI name every file and folder the check refuses, each with its path, the way the
plugin's connect message and doctor row already do.

## Why

- The check stops at the first file or folder it refuses, so these places named
  one per try, and a folder's reason carries no path. The pre-flight row said "it,
  or a folder above it" without saying which.
- Only the report changes. What the check accepts or refuses, the steps and the
  offered command stay as they were, and no step is added.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46226#issuecomment-7634729518 --
  the maintainer decision on record on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46226#issuecomment-7359486164 --
  the three places, listed by the issue's filer.
- https://github.com/kirodotdev/KiroCrew/pull/50432 -- the merged change that names
  them for the plugin's connect message and doctor row.
