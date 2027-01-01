# Cloud doctor also reports the plugin folder a gateway started without it on its PATH leaves off

Summary: When `kirocrew cloud doctor` finds the Session Manager plugin through its own PATH in an install folder and a gateway started without those folders on its PATH would leave that folder off its aws and ssh children's PATH, doctor warns with the folder and why and says a gateway started from this terminal finds it; the exit code, connect, launch and what is accepted are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

When `kirocrew cloud doctor` finds the Session Manager plugin through its own
PATH in `/usr/local/bin` (or another install folder Kiro Crew falls back to),
and a gateway started without those folders on its PATH would leave the
plugin's folder off the PATH it gives its aws and ssh programs, doctor warns
with that folder and why, says a gateway started from this terminal finds it,
and keeps the exit code, connect, launch and what is accepted unchanged.

## Why

- Doctor said "found" because its own PATH holds the folder, while a gateway
  started without it, from the Dock or Finder for example, leaves the folder
  off and its connects fail.
- For the same account with the same `KIROCREW_PROVIDER_BIN_STRICT` setting
  the folder check gives the same answer in any process, so doctor can say it
  without reaching a running gateway. It extends the 2026-12-10 entry
  (`2026-12-10-an-accepted-session-manager-plugin-whose-folder-is-left-off-is-reported-with-that-folder.md`)
  to doctor's view of such a gateway and changes no check, folder list or
  refusal.
- It was checked on Linux only.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46308#issuecomment-7649213652 --
  the maintainer decision on record on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46308 -- the issue, which keeps
  the macOS cases this decision leaves open.
