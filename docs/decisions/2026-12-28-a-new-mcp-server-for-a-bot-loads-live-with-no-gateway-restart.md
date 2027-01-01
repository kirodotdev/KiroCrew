# A new MCP server for a Bot loads live, with no gateway restart

Summary: A shared MCP server a Bot's card or Add abilities adds loads live with no gateway restart, and nothing says a restart is needed (supersedes both 2026-11-23 Bot MCP restart entries).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-11-23-a-change-card-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md
Supersedes: 2026-11-23-add-abilities-says-when-a-bots-new-mcp-server-needs-a-gateway-restart.md

## Decision

When a Bot's capabilities change card or **Add abilities** adds a server the gateway shares, and the running gateway does not yet serve that launch, the gateway admits the new launch live and the Bot's worker gets the server with no gateway restart; the card and the page no longer say a restart is needed. A launch nobody approved stays unwrapped until it is approved, as before. This holds from the pull request that builds it (tracked in #61005); until then the current behaviour stands.

## Why

- The owner's words: "用户不希望重启，如果一定要重启不能让用户跑去别的地方跑命令或者点击" (users do not want to restart; if a restart is truly needed, they must not have to go somewhere else to run a command or click), and "要重启的改动你顺便看看是不是都真的需要重启" (check whether each change that restarts really needs a restart).
- The 2026-11-23 entries chose a line on the card because the gateway's daemon read its launch targets once, at start. Admitting a target that only adds to the shared set removes that reason; the existing servers keep running.

## Evidence

- The owner's ruling, restated on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/61009#issuecomment-8137384658
- The design: `docs/request-for-change/rfc-agent-self-change.md` (Live loading).
