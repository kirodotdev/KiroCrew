# A deny rule on one tool keeps a built-in server's other tools granted after a restart

Summary: A `hooks.auto_deny_tools` rule naming one tool of a built-in server the spec grants whole leaves each of its other tools its own grant at boot, from the tools the server declares; a third-party server whose whole grant only the spec holds, or a built-in one under another name, keeps asking after a restart, and granting its tools one by one is the workaround.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

When a `hooks.auto_deny_tools` rule names one tool of a Kiro Crew built-in server that the agent spec grants whole, each of that server's other tools gets its own grant at boot, before the first probe, from the tools the server declares, while the denied tool stays refused; for a third-party server whose whole-server grant only the agent spec itself holds, or a built-in server mounted under another name, the other tools keep asking after a restart, and granting them one by one is the workaround.

## Why

- A built-in server's tools are known without a probe, so its other tools can get their grants on the pass that runs at boot, and the grant written is never wider than the whole-server grant it replaces.
- Remembering a withheld whole-server grant until the probe arrives would need every writer of the allowed-tools list to keep that record in step, which is more than this needs; asking is the safe direction, and a one-tool grant survives restarts.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44187#issuecomment-7248774979 -- the maintainer's decision comment.
- https://github.com/kirodotdev/KiroCrew/issues/44187 -- the deferred finding this decision answers.
- https://github.com/kirodotdev/KiroCrew/pull/44161 -- the change it completes.
