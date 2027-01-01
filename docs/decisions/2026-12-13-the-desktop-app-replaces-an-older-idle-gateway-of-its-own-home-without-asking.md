# The desktop app replaces an older idle gateway of its own home without asking

Summary: At launch the desktop app stops and replaces a gateway with no dialog when it is older than the app's bundled version, local, of the same home and idle (no running turn, workflow or cron); when it is not idle the app shows one two-button dialog (supersedes, in part, the 2026-11-10 entry and the 2026-12-08 entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13
Supersedes: 2026-11-10-updates-never-restart-a-running-gateway.md (in part), 2026-12-08-updates-install-overnight-and-never-pop-up.md (in part)

## Decision

When the desktop app starts and finds a gateway already on its port, it may
stop that gateway and start its own, with no dialog, when all four hold: the
gateway is older than the app's bundled version, it is local, it serves the
same home, and it is idle (no running turn, workflow or cron). When work is
running, or the gateway cannot say whether it is, the app shows one dialog with
two buttons, stop the work and update or keep the old version, as pull request
46470 builds it.

Superseded in part: in the 2026-11-10 entry, "No path applies an update to, or
restarts, a gateway that is running", for this one launch-time replacement of
an older gateway that meets the four conditions, and for the stop a person
chooses on that one dialog. In the 2026-12-08 entry, "No update surface opens by
itself", for that one dialog, which opens only when the gateway is not idle. The idle
replacement opens nothing: the 2026-12-08 rule holds for it. Every other rule
of both entries stands.

## Why

The maintainer, 2026-12-13, on the pull request that builds this design:

> The desktop app may stop and replace a gateway without asking when all of
> these hold: it is older than the app's bundled version, it is local, it
> serves the same home, and it is idle (no running turn, workflow or cron).
> When work is running, show one dialog, as this PR does. This is a narrow
> exception to the 11-10 record "updates never restart a running gateway"; the
> 12-08 rule that updates never pop up still holds for the idle case.

The problem it answers: after an update on macOS, the app kept using the
previous version's gateway, and only a Terminal command moved a person off it.

## Evidence

- Maintainer decision on #46470:
  https://github.com/kirodotdev/KiroCrew/pull/46470#issuecomment-7676491344
- Issue: https://github.com/kirodotdev/KiroCrew/issues/45679
- The design it was chosen over, closed: https://github.com/kirodotdev/KiroCrew/pull/45810
