# An MCP sign-in that a chat harness does not use says so on its MCP Servers row and Connections card

Summary: While chats run on a harness that does not use the dashboard's MCP sign-in and is not Kiro Agent, a row that asked for a sign-in Kiro Crew does not hold says those chats do not use it, linking to MCP sign-in by Kiro Crew where that harness reaches it and previews can change; a DCR Connections card carries the existing caveat unless Kiro Crew manages it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

While ordinary chats run on a harness that does not honour a remote MCP server's OAuth and is not Kiro Agent, an MCP Servers row that asked for a sign-in Kiro Crew does not hold carries one line beside its sign-in control, signed in or not: chats on that harness (named) do not use this sign-in. Where that harness reaches MCP sign-in by Kiro Crew through the gateway bridge, the bridge can serve the server, and the build lets feature previews be changed, the line also says, while that preview is off, that turning it on gives those chats a sign-in that works and links to the setting. With the preview on, such a row for a server the bridge can serve carries no line until it is signed in, because its sign-in then goes through Kiro Crew; a row still signed in from before, through Kiro CLI, keeps the plain line, because those chats do not read that sign-in. A row for a server the bridge cannot serve (a legacy SSE server the owner added, or one that sends its own credential header, for example) keeps the plain line, with the preview on or off. The line never says the chat has no tools. The Connections card for a DCR provider (Atlassian, Notion and the others) then carries the existing "Some chats can't use this kind of sign-in yet" caveat too, unless Kiro Crew manages its sign-in. Kiro CLI rows, Kiro Agent rows and rows Kiro Crew holds are unchanged.

## Why

- The report: the dashboard read a remote MCP server as signed in from a grant Claude Code chats never read, and said nothing about it.
- The MCP sign-in by Kiro Crew preview already gives bridged chats, Claude Code included, a sign-in that works; the missing part was the dashboard saying so.
- The smallest change: one row field and a widened existing card flag, with no new sign-in path, no new setting and no change to the preview's default.
- The card reuses its existing caveat rather than the Kiro Agent "type it in a chat once" note, which is wrong on Claude Code: its own sign-in cannot open a browser in a session Kiro Crew starts.
- Not part of it: a Claude Code specific sign-in action, reading Claude Code's own token store, making the preview the default, and the report's server-name clash with `~/.claude.json`.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/45670#issuecomment-7328003180
- Issue: https://github.com/kirodotdev/KiroCrew/issues/45670
