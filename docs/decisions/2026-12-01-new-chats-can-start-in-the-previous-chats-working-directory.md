# A New chat can start in the working directory of the chat the person last had open

Summary: Settings > Chat > Sessions has "Use the Previous Chat's Working Directory for New Chats", off by default; on, a New chat opens in the working directory of the chat the person last had open, directory only; a chosen linked folder keeps its project, a default folder linked elsewhere is skipped, a chat with a Bot or one an agent, app, schedule or channel started lends nothing, and an unusable directory falls back with a notice.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-01

## Decision

Settings > Chat > Sessions has "Use the Previous Chat's Working Directory for New
Chats", opt-in and off by default; on, a New chat the person starts opens in the
working directory of the chat they last had open and carries only that directory,
never its agent, model or memory mode; a folder they pick that is linked to a
project keeps its own project, and a default sidebar folder linked to a different
project is skipped, so the chat is left unfiled; a chat with a Bot, or one an
agent, an app, a schedule or a messaging channel started, lends nothing; when the
directory can no longer be used, the chat opens where new chats start today and a
short notice says so.

## Why

- The request is for a person who picks a project directory for a chat and then
  presses New to stop picking the same directory again every time; making it a
  setting, off by default, keeps New as it is for everyone else.
- A chat a Bot, an agent, an app, a schedule or a channel owns sits in a directory
  that is not the person's pick, so it does not decide where their next chat runs.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43347#issuecomment-7298619551 -- the
  maintainer's ruling on the shape.
- https://github.com/kirodotdev/KiroCrew/issues/43347 -- the request.
