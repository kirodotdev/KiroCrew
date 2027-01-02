# First run and Settings > Agent Harness offer no Kiro CLI choice

Summary: With the Kiro CLI harness removed, first run offers no "Continue with Kiro CLI" and no Kiro CLI row under "Bring your harness" (the list starts on a harness saved before the first chat, else on nothing), Settings > Agent Harness has no Kiro CLI row, and where nothing runs kiro-cli no setup screen probes, updates or offers it. Supersedes the 2026-11-25 and 2026-11-29 first-run entries in part and the 2026-12-07 Agent Harness entry.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18
Supersedes: 2026-11-25-first-run-offers-the-kiro-sign-in-or-bring-your-harness-when-the-built-in-engine-is-on.md; 2026-11-29-first-run-bring-your-harness-starts-on-a-harness-saved-before-the-first-chat.md; 2026-12-07-agent-harness-shows-no-separate-kiro-cli-row-while-kiro-agent-is-offered.md

## Decision

With the Kiro CLI harness removed, first run offers no "Continue with Kiro CLI" and its "Bring your harness" list has no Kiro CLI row, so that list starts on the harness saved in `agent.acp_backend` before the first chat when it has a row there and else on nothing; Settings > Agent Harness has no Kiro CLI row in any state; where no selectable harness runs kiro-cli, first run included, no setup screen probes it, asks to update it or shows its install card; the rest of the 2026-11-25 and 2026-11-29 entries (the Kiro sign-in choices, the "Bring your harness" label and its one line, "You're all set" and its confetti, "Set up later") stands.

## Why

- The maintainer decided on 2026-12-17 that Kiro Crew runs only its own KAS engine, that the Kiro CLI harness is removed and that a saved `agent.acp_backend: "kiro"` resolves to KAS (`2026-12-17-kiro-crew-runs-only-its-own-kas-engine-and-drops-kiro-cli.md`).
- Each superseded rule offers or describes the Kiro CLI harness: the 2026-11-25 one-click "Continue with Kiro CLI" and the list with Kiro CLI first, the 2026-11-29 start on Kiro CLI when it can run, and the 2026-12-07 rule that brings the Kiro CLI row back when Kiro Agent is not offered. With that harness removed, each would offer a choice that runs KAS.
- The 2026-12-17 entry names only the 2026-10-28 and 2026-10-30 entries, so these three are superseded here.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/21843#issuecomment-7801519760 -- the maintainer decision: "The Kiro CLI harness is removed."
- https://github.com/kirodotdev/KiroCrew/issues/21843 -- the tracking issue.
- https://github.com/kirodotdev/KiroCrew/pull/55007 -- the pull request that removes the Kiro CLI harness and adds this entry.
