# With the Runtime Fabric on, a worker starts with only the Crew servers it reports through

Summary: With the Runtime Fabric on, a `kirocrew-worker` session any agent opens and a Bot's own worker start on KAS, Claude Code, Codex and pi with only `kirocrew-core` and `kirocrew-work` (a Bot's worker mounted with session control also keeps `kirocrew-dashboard`) when nothing is named; other servers reach it by name in its dispatch or by a later grant; with the preview off it starts with every MCP server (supersedes, for MCP servers and while the preview is on, one Why line of the 2026-11-04 conductors entry).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13
Supersedes: 2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md (in part: "Ultra Mode wants general ability, so its worker gets every MCP server and skill from the start", for MCP servers only, and only while the Runtime Fabric feature preview is on)

## Decision

With the Runtime Fabric feature preview on, a `kirocrew-worker` session any agent
opens, and a Bot's own worker, start on KAS, Claude Code, Codex and pi with only
`kirocrew-core` and `kirocrew-work` (a Bot's worker mounted with session control
also keeps `kirocrew-dashboard`) when whoever opens them names no MCP servers, a
worker opened by a narrowed session keeps that session's set without its grants,
every other server its opener can give reaches it by name in its dispatch or by a
later grant, and with the preview off, or on another backend under an opener that
is not narrowed, the worker starts with every MCP server, as before.

## Why

- The change is for many automation-started sessions at once with little memory
  each, and a worker that starts every MCP server is what costs the memory.
- The preview is off by default.
- The 2026-11-04 Decision stands unchanged: new MCP servers and skills go to
  workers, never to conductors. Only its Why line about the worker's MCP servers
  is replaced, and only while the preview is on.
- This record is about workers. Sub-agents and workflow and task steps are not
  part of it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/51476#issuecomment-7679031026 -- the
  maintainer's decision, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/pull/51476 -- the pull request.
