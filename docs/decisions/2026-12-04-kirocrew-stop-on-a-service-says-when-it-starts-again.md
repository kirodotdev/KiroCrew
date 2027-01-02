# `kirocrew stop` on an installed service says when it starts again and how to keep it stopped

Summary: When `kirocrew stop` stops an installed service, its success line says that an enabled service starts again at the next boot or login and names a command that keeps it stopped (today `kirocrew service uninstall`).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-04

## Decision

When `kirocrew stop` stops an installed service, its success line says that an
enabled service starts again at the next boot or login and names a command that
keeps it stopped; today that command is `kirocrew service uninstall`, and a
later command that keeps the service installed but stopped may be named beside
or instead of it.

## Why

- The stop leaves the systemd unit or launchd agent enabled, so the gateway
  comes back at the next boot or login, and the old line said only how to
  remove the service.
- The maintainer's ruling: the message fixes what the issue reports for every
  service user today with a one-line change, while `kirocrew service disable`
  and `enable` are a larger change that stays in its own pull request. So the
  line names `kirocrew service uninstall` today, and that later command may
  join or replace it.
- The README and `cli.sh` already say the same since the 2026-11-22 entry
  (`2026-11-22-the-readme-and-installers-say-how-to-stop-kiro-crew.md`).

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/38465#issuecomment-7400691000 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/38465 -- the issue.
