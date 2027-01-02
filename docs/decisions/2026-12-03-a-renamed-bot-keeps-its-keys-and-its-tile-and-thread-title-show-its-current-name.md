# A renamed bot keeps its keys, and its Workspace tile and thread title show its current name

Summary: Renaming a bot renames none of its keys (workspace, folder on disk, chat thread key, memory store); its own thread's title follows its current name unless a person titled it, or its agent did when a person asked; the Workspace tile rule of the 2026-11-11 entry is unchanged (supersedes that entry, wording only).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03
Supersedes: 2026-11-11-a-renamed-bot-keeps-its-workspace-and-the-tile-shows-the-bots-current-name.md

## Decision

Renaming a bot renames none of its keys (its workspace name, the folder on
disk, its chat thread's key and its memory store keep the names they were
created with), while its own chat thread's title follows the bot's current
name unless a person titled it, or its agent did when a person asked; the
Workspace tile on the bot's Profile shows the bot's current name only when the
stored workspace is exactly `member-<the bot's id>`, with the stored name as
the tile's tooltip, and any other workspace (`default`, a named workspace, one
made for another bot, or a `member-` name shortened or numbered at creation)
keeps showing its stored name.

## Why

- Wording only: the 2026-11-11 entry said renaming a bot renames nothing else
  and that its chat thread keeps the name it was created with, and meant the
  bot's keys, the thread's key among them; the thread's title (on the next
  open) and the bot's home folder in the sidebar already followed a renamed
  bot when that entry was written.
- The workspace name is a key that session history search and other bots rely
  on, so renaming or moving it risks hiding past sessions or losing writes in
  a folder that is in use.
- Opaque folder names for new workspaces were considered too; they would
  change how every new workspace is named and do nothing for the bots that
  already exist.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44896#issuecomment-7379160897 --
  the maintainer's ruling on the thread title.
- https://github.com/kirodotdev/KiroCrew/issues/32466#issuecomment-6784485309 --
  the 2026-11-11 ruling.
- https://github.com/kirodotdev/KiroCrew/issues/32466#issuecomment-6784886260 --
  the exact rule the tile ships with.
- https://github.com/kirodotdev/KiroCrew/issues/32466#issuecomment-6712999314 --
  the three options the 2026-11-11 ruling chose between.
- https://github.com/kirodotdev/KiroCrew/issues/32466 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/44896 -- the report.
