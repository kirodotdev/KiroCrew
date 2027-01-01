# Settings > Agent Harness shows no separate Kiro CLI row while Kiro Agent is offered

Summary: Settings > Agent Harness lists no separate Kiro CLI row while Kiro Agent is offered and a Kiro CLI pick would run on KAS; the row returns when Kiro Agent is not offered, and stays while Kiro CLI is the loaded choice or a pick keeps its own v2 launch.
Decided by: bolichen97 (maintainer)
Date: 2026-12-07

## Decision

Settings > Agent Harness lists no separate Kiro CLI row while Kiro Agent is offered and a Kiro CLI pick would run on KAS; the row returns when Kiro Agent is not offered, and stays while Kiro CLI is the loaded choice or a Kiro CLI pick keeps its own v2 launch.

## Why

- Kiro Agent's Engine control already runs kiro-cli, and a stored Kiro CLI pick runs on KAS (`2026-10-28-a-kiro-cli-choice-runs-on-kas.md`), so the separate row offers a second way to pick the same thing.
- The maintainer asked for it: "Agent Harness already has Kiro CLI; remove the separate Kiro CLI row if no function is lost." Nothing is lost: the stored value, the Kiro CLI harness and the first-run picker are unchanged.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/48801 -- the issue that asks for the change.
- https://github.com/kirodotdev/KiroCrew/pull/49082#issuecomment-7507092570 -- the maintainer's decision restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/49082 -- the pull request that adds this entry and implements it.
