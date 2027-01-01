# The gateway boot waits up to 15 seconds for a saved workspace folder that is not there yet

Summary: Once per gateway process, before the task runner is built, the gateway waits up to 15 s for a saved workspace root that is not there yet (a dangling link or an ancestor it cannot write), then resolves the workspace exactly as before; no other lookup, launcher or CLI command waits.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

Once per gateway process, before the task runner is built, the gateway waits up to
15 seconds for a saved workspace root that does not exist yet and cannot be created
because of a dangling link or an ancestor it cannot write, then resolves the
workspace exactly as before; no other workspace lookup, launcher or CLI command
waits.

## Why

- A saved workspace folder on an encrypted volume unlocks a few seconds after
  login, while a gateway started at login is already booting.
- The gateway fixes its task runner's folder from the workspace root at boot, so a
  boot that fell back to the default kept the task runner there until the next
  restart, and a boot whose default failed too stopped.
- 15 seconds keeps a restart inside its readiness budget when the saved folder is
  gone for good.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/45253#issuecomment-7309111720 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/45253 -- the issue.
