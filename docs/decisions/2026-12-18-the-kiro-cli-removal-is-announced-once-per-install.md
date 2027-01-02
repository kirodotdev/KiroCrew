# The Kiro CLI removal is announced once per install, to an install that used Kiro CLI

Summary: The release that removes the Kiro CLI harness shows the owner of an install that used Kiro CLI (a saved `"kiro"` harness or Bot pin) one dialog saying Kiro Crew now includes its own Kiro Agent engine and a saved Kiro CLI choice now runs on it, with a link to Settings > Agent Harness; closed once per install, never during first run, never to a teammate.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

The release that removes the Kiro CLI harness shows the owner of an install that used Kiro CLI before the upgrade one dialog: Kiro Crew now includes its own Kiro Agent engine and no longer needs or uses Kiro CLI, and a saved Kiro CLI choice now runs on Kiro Agent, with a link to Settings > Agent Harness and a "Got it" button. An install counts as having used Kiro CLI when its saved `agent.acp_backend` or `agent.member_acp_backend` is `"kiro"`, or a Bot's saved harness pin is `"kiro"`; a fresh install never counts. Any close of the dialog closes it for the whole install, in every browser. It never shows during first run or while a first-run chapter is open, only the owner's own close dismisses it, and a teammate never sees it.

## Why

- The request was to tell anyone already using Kiro CLI, with this release, that Kiro Crew bundles the engine directly, no longer requires Kiro CLI, and that their setup changes in this version.
- The removal moves a saved Kiro CLI choice onto Kiro Agent without a prompt (`2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md`), so the people whose setup changes are the ones the dialog names, and a fresh install, which had no Kiro CLI setup, is not told.
- It is about the install, not about a browser or a chat, so it is closed once per install, as the KAS telemetry note is (`2026-11-16-the-kas-telemetry-off-notice-is-one-bell-note-per-install.md`). A dialog, not a bell note, because the change applies to every chat at once and the bell is easy to miss on the first load after an upgrade.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/55007#issuecomment-7855387458 -- the maintainer decision.
- https://github.com/kirodotdev/KiroCrew/pull/55007#issuecomment-7847370947 -- the request for the dialog.
- https://github.com/kirodotdev/KiroCrew/pull/55007 -- the pull request that removes the Kiro CLI harness and adds the dialog.
