# First run's "Bring your harness" list starts on a harness saved before the first chat

Summary: With the built-in engine on, first run's "Bring your harness" list starts on the harness saved in `agent.acp_backend` before the first chat when it has a row there, else on Kiro CLI when it can run, else on nothing; the list's order, the first screen and the save keys stay as the 2026-11-25 entry says.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

On a first-run load where the built-in engine is on, the "Bring your harness" list starts on the harness saved in `agent.acp_backend` before the first chat when that harness has a row in the list, else on Kiro CLI when it can run, else on nothing; the list's order (Kiro CLI first), the first screen and the save keys stay as the 2026-11-25 entry says.

## Why

- A harness chosen before the first chat (`kirocrew config set agent.acp_backend`, or a pre-seeded `config.json`) was not the pick on this list, so one Continue could replace it with a harness the owner did not choose.
- The 2026-11-25 entry sets the order of the list, not which row starts picked, so this supersedes nothing.
- The issue's filer, Ray Xu (maintainer), suggested this default, and the engine-off setup page's "Use other coding agents" section already starts on the configured harness.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42784#issuecomment-7250861918 -- the decision.
- https://github.com/kirodotdev/KiroCrew/issues/42784 -- the issue.
