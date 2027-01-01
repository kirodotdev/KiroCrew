# With MCP sign-ins not saved, Connect for a bare-url server signs in on Kiro Crew's own engine and says the sign-in was not saved

Summary: While chats run on Kiro Agent and "Remember MCP sign-ins across sessions" is off, Connect for a server sent to the engine as its bare url (an owner-added MCP server, or a connector with no pre-registered OAuth app such as TickTick) signs in on Kiro Crew's own engine instead of kiro-cli, keeps the sign-in in the engine's memory only, touches nothing in the stored sign-ins, and the card says the sign-in was not saved; pre-registered providers and entries with an `oauth` block or headers keep their current Connect.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

While chats run on Kiro Agent and "Remember MCP sign-ins across sessions" (`agent.kas_persist_mcp_sign_in`) is off, Connect for a server the engine is sent as its bare url (an MCP server the owner added, or a connector with no pre-registered OAuth app, such as TickTick) signs in on Kiro Crew's own engine instead of kiro-cli, keeps the sign-in in that engine's memory only, writes, reads and removes nothing in the stored sign-ins, and the card says the sign-in was not saved; pre-registered providers, entries with an `oauth` block and entries with headers keep their current Connect.

## Why

- Kiro Crew no longer ships kiro-cli, so that Connect failed with an instruction to install kiro-cli that no user of a current install can follow.
- The owner chose not to save sign-ins, so the Connect honors that choice instead of saving the grant.
- Each remaining case needs its own check of what the engine accepts, so it stays for a later change.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55278#issuecomment-7879460466 -- the maintainer's decision for this case.
- https://github.com/kirodotdev/KiroCrew/issues/55278#issuecomment-7859735343 -- the earlier decision to route the fallback through Kiro Crew's own engine without saving the grant.
