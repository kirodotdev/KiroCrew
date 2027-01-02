# A server a global MCP config switches off is not named at session start

Summary: On KAS a server a global MCP config switches off stays off over an agent's own declaration, but the chat's start notice no longer names it (supersedes the 2026-11-21 entry in part: the notice only).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20
Supersedes: 2026-11-21-a-global-mcp-config-switch-off-holds-over-an-agents-own-declaration.md

## Decision

On the KAS backend, Kiro Crew still keeps a server off when a global MCP config
file such as `~/.kiro/settings/mcp.json` switches it off, even when an agent's
own file declares it, but the chat's start notice no longer names that server.

## Why

- The user switched the server off, so a warning in every new chat tells them
  what they chose.
- An agent file Kiro Crew writes can declare a server the user turned off, so the
  warning came back at the start of every session with nothing the user could
  usefully do.
- Only the notice goes. The switch-off still holds over the agent's own
  declaration, for the reasons the superseded entry gives.
- Accepted cost: an agent whose `tools` names a switched-off server loses those
  tools with no line in the chat. The INFO log line the projection writes for
  the withheld server is the only trace.

## Evidence

- The superseded entry,
  `2026-11-21-a-global-mcp-config-switch-off-holds-over-an-agents-own-declaration.md`.
- https://github.com/kirodotdev/KiroCrew/issues/38359 -- the report that led to
  the notice.
- https://github.com/kirodotdev/KiroCrew/pull/56370#issuecomment-7899624879 --
  the decision restated on the pull request, as an agent sign-off for @bolichen97
  under the grant in `2026-12-18-agents-may-sign-off-for-bolichen97.md`, relaying
  his 2026-12-20 request to remove the notice.
