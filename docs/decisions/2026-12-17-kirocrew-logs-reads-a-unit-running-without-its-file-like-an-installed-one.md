# `kirocrew logs` reads a unit that runs without its unit file like an installed one

Summary: When our `kirocrew.service` keeps running after its unit file was removed and the manager reloaded, `kirocrew logs` reads its journal as it does while the file is in place: the system unit's unprivileged read first, then the existing `sudo journalctl` fallback that asks only from a terminal; the per-user unit's `journalctl --user`, with no privilege.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17

## Decision

When our `kirocrew.service` keeps running after its unit file was removed and
the manager reloaded (`LoadState=not-found`), `kirocrew logs` reads that unit's
journal as it does while the file is in place: for the system unit, the
unprivileged `journalctl` read first and then the existing `sudo journalctl`
fallback, which asks only from a terminal; for the per-user unit,
`journalctl --user` with no privilege.

## Why

- The issue expects the journal of the unit that is running, "as it does when
  the unit file is in place".
- The system unit takes the same commands and the same terminal check as an
  installed one, so no new prompt or step is added. Reading only the
  unprivileged journal for this one case would need a branch of its own.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/54455#issuecomment-7792366844 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/54455 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/54456 -- `kirocrew service status`
  reads the same unit as running, with its unit file gone.
