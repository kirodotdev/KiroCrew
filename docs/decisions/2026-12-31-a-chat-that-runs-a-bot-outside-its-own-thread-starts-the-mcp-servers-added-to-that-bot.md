# A chat that runs a Bot outside its own thread starts the MCP servers added to that Bot

Summary: Behind the default-off `bot_chat_own_servers` preview, a dashboard chat that runs a Bot outside its own thread starts the MCP servers added to that Bot, with every limit set on them, or none of them with one line that says why (supersedes, in part, the 2026-11-02, 2026-11-04, 2026-11-09 and 2026-11-23 entries).
Decided by: open -- no maintainer has decided this yet
Date: open -- the day of the maintainer's answer
Supersedes: 2026-11-09-only-a-bots-own-thread-hands-work-to-its-worker.md (in part: such a chat "cannot use abilities added to the bot, which reach only its worker" no longer holds for the MCP servers among them, in the case below; that only a Bot's own thread hands work to its worker stands)
Supersedes: 2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md (in part: a mate's conductor "mounts only Crew's own MCP servers" no longer holds in the case below)
Supersedes: 2026-11-02-a-crewmates-worker-carries-its-template-policy.md (in part: the crewmate's chat "takes nothing from the file" no longer holds for the file's MCP servers and the limits on them, in the case below)
Supersedes: 2026-11-23-bot-chats-may-mount-owner-approved-app-servers.md (in part: "a mate's conductor still mounts no other non-Crew server" and "the Bot's chat takes nothing from the Bot's own file" no longer hold in the case below; what it says about app servers stands)

## Decision

Behind the default-off `bot_chat_own_servers` feature preview, a dashboard chat that runs a Bot outside its own thread (from the agent picker or as a chat folder's default agent) starts the MCP servers added to that Bot, with every limit set on them, and where a limit cannot be applied in that chat it starts none of them and says why in one line.

## Scope

- The Bot's own thread does not change: it does not start these servers, and it hands work to its worker.
- Such a chat gets the MCP servers alone. It gets no worker, and none of the Bot's skills, hooks, permission rules or prompt.
- Agent channels, Slack, Discord, apps' chats and side chats do not get the servers.
- An app's servers keep following the 2026-11-23 entry.
- The Ultra Mode conductor does not change.

## Why

- By the 2026-11-09 entry such a chat does the work itself. It has the Bot's memory and lacks the Bot's tools, so people have to choose between the two in each chat.
- The 2026-11-04 entry keeps a conductor simple because it only dispatches. This chat dispatches to nobody.
- The preview is off by default. With it off, every chat runs as before.

## Downsides

- Each such chat starts its own copy of each server.
- A result of one of these servers lands in a chat that holds the Bot's memory. The chat runs in the approval mode set for the Bot, or in the one the owner picked in that chat, so on Trust its calls run without a card, as they do in the Bot's worker.
- A server taken off the Bot answers until the chat is reloaded: at once in an idle chat, at the end of the turn in a busy one.

## Evidence

- The maintainer's decision, on the pull request that adds this entry: open -- the link to the answer goes here
- https://github.com/kirodotdev/KiroCrew/issues/33996#issuecomment-8048526307 -- the question, with this answer as choice 1.
- https://github.com/kirodotdev/KiroCrew/issues/33996#issuecomment-7337856472 and https://github.com/kirodotdev/KiroCrew/issues/33996#issuecomment-7532789675 -- two people who have to choose between memory and tools.
