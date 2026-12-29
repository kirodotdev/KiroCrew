# Coming from kiro-cli

Kiro Crew does not run kiro-cli. Its default harness, KAS, runs Kiro Crew's own
pinned copy of the `@kiro/agent` engine (the engine kiro-cli's v3 runs) over the
Agent Client Protocol, on Kiro Crew's own sign-in (or a Kiro API key). Your agent files, MCP servers
and steering carry over; kiro-cli itself and its login do not, and you do not
need kiro-cli installed. What Crew adds
is everything a single terminal session does not keep: chats that persist,
memory, schedules, messaging channels, and sessions that hand work to other
sessions.

## What carries over

| From kiro-cli | In Kiro Crew |
|---|---|
| Your login (`kiro-cli login`) | Not read. Sign in to Kiro from the **Kiro account** tab in Settings (or `kirocrew kas login`), and Crew then holds that sign-in itself. |
| Agents in `~/.kiro/agents/` and a project's `.kiro/agents/` | Switch a chat to one with `/agent <name>`; agents in `~/.kiro/agents/` are also offered by the agent chip under the message box. A project agent needs the chat to have that project as its folder. JSON and markdown agents both run on KAS ([Agents](agents.md#markdown-agents)). |
| MCP servers in `~/.kiro/settings/mcp.json` | Merged into the default `kirocrew` agent. A custom agent keeps its own `mcpServers`, and on KAS it also loads `~/.kiro/settings/mcp.json` and the workspace `.kiro/settings/mcp.json` only when it sets `"includeMcpJson": true` (or `useLegacyMcpJson`). An agent file you already had when this rule reached KAS, and that sets neither key, keeps loading those servers on KAS. Add more on the **MCP Servers** page (`/mcp`, see [Connections](connections.md)). |
| Steering in `~/.kiro/steering/` and `<project>/.kiro/steering/` | Loaded into each session, as in the terminal ([Steering files](steering-and-hooks.md#steering-files)). Project steering needs the chat to have that project as its folder (see below). |
| Skills in `~/.kiro/skills/` | Not read by the default agent, whose skills live in `~/.kiro/crew/skills/`. Add `~/.kiro/skills` under **Settings → Skills → Extra skill paths** to use them there ([Skills](skills.md)). |
| Slash commands | `/agent <name>`, `/compact` and `/clear` work in the chat box on KAS, as do Crew's own `/goal`, `/prompts`, `/side` and `/workflow`; in the dashboard's Chat page, `/fork <prompt>` forks the session and sends the prompt to the fork. Crew answers `/code`, `/context`, `/help`, `/hooks`, `/knowledge`, `/mcp`, `/model`, `/tools` and `/usage` itself on KAS, from the dashboard's own state or KAS's own verb; an argument it does not handle, and kiro-cli's other commands, get a notice that the command doesn't work there. Terminal-only ones such as `/quit`, `/chat`, `/paste`, `/editor` and `/tangent` are refused everywhere. |

## What Crew adds

- **Chats that persist.** Leave one and come back from the sidebar, file it in a
  folder, or let one chat open and drive others ([Dashboard](dashboard.md),
  [Session control](session-control.md)).
- **Memory.** Preferences, project facts and your corrections carry across
  chats ([Memory](memory-and-learning.md)).
- **Schedules.** "Every weekday at 9am, check my pipelines"
  ([Cron jobs](cron-and-scheduling.md)).
- **Channels.** Talk to it from Slack, Telegram and other messaging apps,
  including on your phone ([Chat channels](index.md#chat-channels)).
- **Sub-agents and conductors.** Fan work out to background workers, or have one
  chat split a goal across several ([Subagents](subagents.md),
  [Work ledger](work-ledger.md)).

## Why it behaves differently

A new Crew chat runs Crew's own agent, `kirocrew`, not kiro-cli's
`kiro_default`. It has a different system prompt, and Crew adds context to it:
your memory, learned corrections, the skill catalog, and rules for how replies
render in the dashboard. That is why the same request can get a different
answer, or a different approach, than it would in `kiro-cli chat`.

To work with a CLI-style agent instead:

- **Your own agent.** Pick any agent from `~/.kiro/agents/` with the agent chip
  under the message box, or type `/agent <name>`. A JSON agent works on KAS.
- **kiro-cli's built-in `kiro_default`.** KAS has no safe match for kiro-cli's
  built-in agents (`kiro_default`, `kiro_planner`, `kiro_guide`): a chat that
  picks one does not start, and the message names Kiro Crew's default agent to
  pick instead. The Kiro CLI harness can no longer be chosen (a saved `kiro`
  runs on KAS), so to use a built-in agent, run `kiro-cli --agent <name>` in a
  chat's **Terminal** tab (below), or use your own agent.
- **Make it the default for new chats.** Open **Customize → Custom agents** and
  pick it in **New sessions use**. This writes `agent.default_agent`. The picker
  offers agents in `~/.kiro/agents/`, not a project's `.kiro/agents/` and not
  kiro-cli's built-ins.

On any agent, Crew still adds memory, learned corrections and the dashboard
reply rules. A custom agent in `~/.kiro/agents/` can set
`"includeCrewContext": false` to drop Crew's block of dashboard rules and its
dashboard-tool reminders; some reply-format guidance still comes. On KAS,
Codex and Claude Code it is sent with the first message of a conversation,
and again after anything that empties or restarts it (a compaction, `/clear`, a
stopped turn, a restart) or when that guidance changes, in a chat with a crew
member too. On every other harness it is sent with each message.
To keep memory and learned corrections from your other chats out of every chat
on one agent, set `"includeCrossSessionContext": false` in its spec
([Agent Spec Field Reference](agent-spec-fields.md#session-context)).
To leave memory out of one chat, pick
**Temporary** in the memory mode button above the message box before the first
message ([Memory modes](memory-and-learning.md#memory-modes)).

## Running kiro-cli inside Crew

Open a **Terminal** tab in a chat's side panel. It is a real shell in the chat's
working directory, so `kiro-cli chat` runs there exactly as in your own
terminal. Highlight output and choose **Send to chat** to hand it to the Crew
chat ([Terminal](dashboard.md#terminal)).

## Sessions

A kiro-cli session you ran in a terminal and a Crew chat are separate. Crew's
History lists Crew chats only, and a terminal session cannot be continued as a
Crew chat.

## Giving Crew a task the way you gave the CLI one

- **Point it at your repo.** kiro-cli works in the directory you start it from.
  A Crew chat works in its project folder: set it with the project button in the
  message box, or start the chat in a sidebar folder that has a linked project.
  Without one, it works in Crew's own workspace, not your repo.
- **Choose how much it may do unasked.** kiro-cli asks before running tools
  unless you trust them. In Crew, the approval-mode picker in the message box
  sets this: Normal, Reads and Trust apply to that chat, while YOLO
  auto-approves every session on this Kiro Crew, or one chat when you turn it on
  per chat. YOLO also passes the denied-command rules you turned on, except a few
  that ask on every call; floors, credential and self-protection rules, and rules
  your organization pins still refuse
  ([What Trust and YOLO ask](security-model.md#what-trust-and-yolo-ask)).
- **Pick the agent and model first.** The agent chip and the model button set
  both per chat, so a chat stays on what you chose.
- **One task per chat.** A chat keeps its history, so a fresh task gets a fresh
  chat; the old one stays in the sidebar to come back to.
