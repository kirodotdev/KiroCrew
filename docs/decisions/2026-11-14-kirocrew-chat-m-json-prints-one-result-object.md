# `kirocrew chat -m ... --json` prints one result object and exits by its `ok`

Summary: `kirocrew chat -m '<message>' --json` prints one ASCII-only JSON line (`schema`, `ok`, `text`, `model`, `usage`, `error`) after the backend is shut down and exits 0 exactly when `ok`, else 1; `--json` without a non-empty `-m` exits 2; plain mode is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-14

## Decision

`kirocrew chat -m '<message>' --json` prints, after the backend is shut down, one
ASCII-only JSON line and nothing else on stdout, and no object on Ctrl-C: `schema` 1 (an
added field keeps it), `ok`, `text`, `model`, `usage` (eight `TurnUsage` counts, `null` only
when not finite) and `error` (`null` or `{kind, message}`, `kind` `timeout`, `sandbox` or
`backend` by where it failed; a later kind is a failure too); exit 0 exactly when `ok`, else 1;
`text` and `error.message` redacted; `--json` without a non-empty `-m` exits 2; plain mode is unchanged.

## Why

A script calling `kirocrew chat -m` could not tell a partial answer, the usage or the failure.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/34361#issuecomment-6885960223 (the decision)
