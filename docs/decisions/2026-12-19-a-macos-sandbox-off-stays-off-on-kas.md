# On macOS an `agent.sandbox: "off"` KAS session runs without Kiro Crew's sandbox whether or not kiro-cli is installed

Summary: With `agent.sandbox: "off"` a KAS session on macOS runs without Kiro Crew's sandbox whether or not kiro-cli is installed; Kiro Crew never raises the operator's sandbox setting on its own.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-19

## Decision

With `agent.sandbox` set to `"off"`, a KAS session on macOS runs without Kiro Crew's sandbox whether or not a kiro-cli binary is found, and Kiro Crew never raises the operator's sandbox setting on its own; `"auto"` and `"strict"` are unchanged.

## Why

- The maintainer's words on 2026-12-19: "Mac 上 sandbox: off就应该保持off, 不应该擅自改用户配置" (on a Mac, `sandbox: off` must stay off; Kiro Crew must not change the user's setting on its own).
- PR #55007 wrapped such a session at `"auto"` when it found kiro-cli, to stand in for kiro-cli's own confinement. No entry recorded that, and it overrode a setting the operator chose.
- It matches `2026-11-23-one-harness-can-run-sandboxed-while-the-sandbox-is-off.md`: "A default floor would override an agent.sandbox: "off" the operator chose, so there is none."

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56031#issuecomment-7881255964 --
  the maintainer restates this decision (item 1).
- https://github.com/kirodotdev/KiroCrew/issues/56028 -- the issue, item 5.
- https://github.com/kirodotdev/KiroCrew/pull/55007 -- the pull request that added the carry.
