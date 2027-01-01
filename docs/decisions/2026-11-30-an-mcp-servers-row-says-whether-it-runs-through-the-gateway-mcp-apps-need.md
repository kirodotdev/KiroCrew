# An MCP server's row says whether it runs through the gateway that MCP Apps need

Summary: On MCP Servers → Sharing, the Details line of a row with Share on while the switch at the top is off says the server runs through the gateway, which MCP Apps need, and that only using one copy for all chats waits for that switch; a row with Share off says its MCP Apps show as plain text until Share is on; the column, the switch and the state chips keep their labels, and no notice is added on the tool call.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

On MCP Servers → Sharing, the Details line of a row with Share on while the
switch at the top is off says the server runs through the gateway, which MCP
Apps need, and that only using one copy for all chats waits for that switch; the
Details line of a row with Share off says its MCP Apps show as plain text until
Share is on. The column, the switch and the state chips keep their labels, and
no notice is added on the tool call.

## Why

- The row with Share on said the setting took effect only once sharing was on,
  although the server already runs through the gateway and its MCP Apps can
  render; the row with Share off did not say its MCP Apps fall back to plain
  text.
- Since #43846, the gateway routes every stdio server declared in the global or
  an agent's MCP config by default, so the Details line is where someone who
  turned a switch off looks.
- Renaming the column, changing the chips or adding a tool-call notice is a
  larger change than this report needs.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43498#issuecomment-7295272277 --
  the maintainer decision on the issue.
