# Background turns of a Kiro CLI harness choice run on Kiro Crew's KAS path wherever the installed kiro-cli runs its v3 engine

Decided by: Ray (project owner, @buluoray)
Date: 2026-12-09

## Decision

With `agent.acp_backend` stored as `"kiro"`, the background turns that run on `kirocrew-lite` (history and skills consolidation, auto title, the `_bg` one-liners) run on KAS. This applies once this host's kiro-cli has run its v3 engine once without refusing it, while KAS is selectable and `agent.kas_bundle` is off. That spawn takes kiro-cli's own relay and kiro-cli's own sign-in. Chats keep the Kiro CLI choice. Every other harness choice keeps its own background turns, and so does the Kiro CLI id that an unusable choice degrades to. Where KAS cannot run, the background stays on Kiro CLI and the gateway log says why.

## Why

- On Kiro CLI, `kiro-cli --agent kirocrew-lite` loads `~/.kiro/agents/kirocrew-lite.json` as it finds it. A program that writes its own MCP server into every spec in that folder gets that server mounted, so the zero-tool check refuses every consolidation turn. On KAS, Kiro Crew sends the spec itself.
- The Kiro CLI zero-tool check stays as it is (the decision on #37513). The background simply no longer runs there.
- Other harness choices keep their background turns. Moving them would change which account pays, and it would need a Kiro sign-in those users may not have.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50523 -- the Decision section of the issue Ray filed, which states the decision and its narrowing.
- The pull request that adds this entry and implements it.
