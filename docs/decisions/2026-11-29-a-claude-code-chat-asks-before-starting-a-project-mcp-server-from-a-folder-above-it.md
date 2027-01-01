# A Claude Code chat asks before it starts a project MCP server from a folder above its own

Summary: In a Claude Code chat, a server in the `.mcp.json` of a folder above the chat's folder waits for the person's approval as one in the chat folder's own file does; the home folder's file is not held unless it is the chat's folder, and such a file naming a server Kiro Crew cannot pass is held whole while the session still starts; the person's own user servers and plugins keep starting in ordinary chats.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

In a Claude Code chat, a server in the `.mcp.json` of a folder above the chat's folder, up
to but not including the filesystem root, waits for the person's approval as a server in
the chat folder's own `.mcp.json` does: on by default with no setting, one
`mcp.project_server` card per held server, approved in the folder that holds the file. The
person's home folder's `.mcp.json` is not held unless it is the chat's folder, and a name
two of these files define is held while either entry is unapproved. A file above the
chat's folder with an unapproved server Kiro Crew cannot pass is held whole for that
session (it then runs only Kiro Crew's own servers) instead of stopping it. Otherwise the
person's own Claude Code user servers and plugins keep starting in ordinary chats.

## Why

- Claude Code reads the `.mcp.json` of the chat's folder and of every folder above it as
  the chat's project servers. It can skip an entry it cannot use and run a farther one
  under the same name, so a name stays held while any of its entries is unapproved.
- A project's servers come with the folder rather than from the person; the home folder's
  file is the person's own config, where Kiro Crew writes the servers it discovers.
- Holding such a file whole keeps every chat below it starting, so the one exception of the
  2026-11-25 entry stays limited to the chat folder's own file.
- Limiting the person's own user servers and plugins in ordinary chats changes behaviour
  users rely on and needs a design sign-off of its own.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/30171#issuecomment-7254470475
- Issue: https://github.com/kirodotdev/KiroCrew/issues/30171
- Builds on: https://github.com/kirodotdev/KiroCrew/pull/42182
- Extends, without superseding:
  2026-11-25-a-project-mcp-file-naming-a-server-kiro-crew-cannot-pass-stops-that-folders-session.md
