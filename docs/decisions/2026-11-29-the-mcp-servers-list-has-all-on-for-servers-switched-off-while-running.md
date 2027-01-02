# The MCP servers list has All on for servers that need no confirming

Summary: The MCP Servers tab also has All on, in one Switch all menu with All off, which stages the Kiro Crew switch on for the usual Apply only for listed servers that need no confirming: one switched off there while it ran whose launch settings have not changed since, a built-in server and an installed app's server; a registry install or custom add nobody has switched on stays off (supersedes, in part, 2026-11-23-the-mcp-servers-list-has-all-off-and-no-all-on.md: "there is no All on").
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29
Supersedes: 2026-11-23-the-mcp-servers-list-has-all-off-and-no-all-on.md (in part: "there is no All on")

## Decision

The Customize → MCP Servers tab has **All on** beside All off, the two in one
Switch all menu beside Probe MCP servers so the toolbar keeps two controls; All
on stages the Kiro Crew switch on, for the usual Apply, for every listed server
whose switch is live and off and that needs no confirming: one that was running
in Kiro Crew when the user switched it off in this list and whose launch
settings have not changed since, a built-in Kiro Crew server, and an installed
app's server; a registry install or custom add nobody has switched on, a server
switched off before this decision, a row the shared config disables and a row
staged for uninstall stay as they are, and nothing writes
`~/.kiro/settings/mcp.json`.

## Why

- All off covers going from a full set of servers to a minimal one; going back
  still took one click per server.
- All on was left out because the list could not tell a server waiting to be
  confirmed from one the user switched off. A record Kiro Crew keeps when a
  running server is switched off tells them apart, and a new install never gets
  one, so how a new server is confirmed does not change.
- The record is kept at switch-off, not at the first switch-on the reporter
  suggested: servers that were already on, such as ones from the Kiro IDE
  config, were never switched on in this list.
- A changed launch (an edited command, arguments, environment or URL) is not
  confirmed by the old one, so such a server needs its own switch again.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/39883#issuecomment-7249240688 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/39883 -- the issue, including
  the reporter's proposal.
