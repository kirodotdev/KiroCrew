# Update overnight is off by default

Summary: Update overnight (`overnight_update`) is off by default in the gateway, the dashboard and the desktop app: an absent key reads off and only an explicit `true` turns the overnight restart and the desktop background download on (supersedes, in part, the 2026-12-08 entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18
Supersedes: 2026-12-08-updates-install-overnight-and-never-pop-up.md (in part)

## Decision

**Update overnight** (`overnight_update`) is off by default. A config with no
`overnight_update` key reads as off, and only an explicit `true` turns the
overnight restart on; an install that already wrote `true` (for example by
turning the switch on in Settings > About) keeps it on. The gateway, the
dashboard and the desktop app all read an absent value as off, and the desktop
app's background download follows the same switch, so it is off by default too.

Superseded in part, in the 2026-12-08 entry: "on by default for every install";
"every install starts with the overnight update on"; and, for the desktop app,
"(on when it never had one)", which is now off. The old `auto_update` value still
does not carry over in either direction. Every other rule of that entry, and of
the 2026-12-13 entry on what the restart waits for, stands: no update pop-ups,
the update pill and Settings > About stay, and with the switch on the restart
and the resume work as before.

## Why

The maintainer asked on 2026-12-18 to set the nightly auto update default to
off, and restated the ruling on the pull request and the issue below.

## Evidence

- Maintainer ruling on the pull request: https://github.com/kirodotdev/KiroCrew/pull/55431#issuecomment-7852953448
- Issue: https://github.com/kirodotdev/KiroCrew/issues/55418
