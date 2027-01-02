# The machine owner may replace one Bot's working instructions and tool list; every other Bot stays as it is

Summary: The machine owner may replace one Bot's working instructions and complete tool list in its own chats (Crew API field `behavior`), the owner's MCP servers and named sub-agents included; the Bot still runs on its conductor, and the earlier rules on a Bot's MCP servers, sub-agents, work ledger, empty replies, Focus, reply style, pinned memory and background jobs hold for every Bot without the setting.
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2027-01-02
Supersedes: 2026-10-03-every-agent-turn-ends-with-text-or-nothing-to-do.md (in part: only for a Bot with `behavior`, a turn whose tools ran and that the engine then ended by itself without text has ended normally, unless the context was compacted during it)
Supersedes: 2026-10-17-crewmate-chat-hands-off-to-worker-sessions.md (in part: only for a Bot with `behavior`, whose own chat may start the sub-agents its owner names)
Supersedes: 2026-11-02-a-crewmates-worker-carries-its-template-policy.md (in part: only for a Bot with `behavior`, "takes nothing from the file" no longer holds: its chat has the listed tools of the servers in its file, and the limits in that file hold there; 2026-11-23-bot-chats-may-mount-owner-approved-app-servers.md says the same words again and is narrowed the same way)
Supersedes: 2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md (in part: only for a Bot with `behavior`, whose own chat has the MCP tools its owner lists)
Supersedes: 2026-11-06-every-task-a-bot-dispatches-goes-into-its-work-ledger.md (in part: only for a Bot with `behavior`, which has the ledger only when its owner lists the ledger's tools)
Supersedes: 2026-11-09-only-a-bots-own-thread-hands-work-to-its-worker.md (in part: only for a Bot with `behavior`, whose other chats have the listed tools too)
Supersedes: 2026-11-15-every-bot-thread-tracks-its-work-in-the-ledger.md (in part: only for a Bot with `behavior`, which is not taught the ledger)
Supersedes: 2026-11-24-conductors-hand-work-to-sessions-and-engine-sub-agents-replace-spawn-run.md (in part: only for a Bot with `behavior`, whose own chats may start the agents its owner names, through Kiro Crew's own sub-agent tools; the engine's own sub-agent tool stays out of them; 2026-12-07-a-bots-chat-draws-one-line-when-memories-are-sent-to-it.md says the same words again and is narrowed the same way)
Supersedes: 2026-12-06-a-bots-own-soul-sets-how-it-talks-over-the-reply-style.md (in part: only for a Bot with `behavior`, the owner's instructions take the place of the Soul and of the reply style)
Supersedes: 2026-12-18-a-bots-soul-is-shown-as-focus.md (in part: only for a Bot with `behavior`, which is sent no Focus)
Supersedes: 2026-12-18-pinned-memory-is-on-by-default.md (in part: only for a Bot with `behavior` whose `memory` is `false`, which is sent none of its pinned memories and pins none; what is stored is kept, and with `memory` on they are sent as before)
Supersedes: 2026-12-21-kas-background-jobs-graduate-from-feature-previews.md (in part: only for a Bot with `behavior` whose `tools` does not name the job tools, which has no background jobs in its own chat; 2026-12-17-a-bots-job-turn-asks-nobody.md says the same again and is narrowed the same way)
Supersedes: 2026-12-24-a-stale-bot-page-gets-one-heartbeat-hint.md (in part: a Bot with `behavior` is not sent the hint)
Supersedes: 2026-12-29-while-a-slow-result-is-pending-the-agent-does-ready-work-and-starts-independent-slow-work-together.md (in part: a Bot with `behavior` is not sent that guidance)

## Decision

For one Bot, by a setting that only the machine owner can make, the owner's instructions take the place of Kiro Crew's working instructions, reply style and Focus in that Bot's own chats, and the owner's list is the complete tool list there, the tools of the owner's MCP servers and the named sub-agents included; the Bot stays on its conductor, Kiro Crew's safety text, the permanent rules, approvals, the sandbox and the policy stay, and nothing changes for a Bot without the setting.

## Why

- An owner who automates a gateway has a program that hands out the work and keeps its state. Instructions that tell the Bot to hand out work and to keep a ledger itself work against that program.
- The 2026-11-04 entry says that "a change that adds capability to a conductor or binds Ultra Mode or mates back to custom agents needs an explicit owner decision." This entry is that decision, for this one setting.
- The engine's own sub-agent tool stays out of a Bot's chat, as `2026-11-24-conductors-hand-work-to-sessions-and-engine-sub-agents-replace-spawn-run.md` says. What ends, for a Bot with the setting, is that its own chats only hand work to separate sessions: they may start the agents the owner names, and only Kiro Crew's own way.
- This entry does not change `2026-10-28-every-crewmate-on-a-user-level-agent-moves-to-the-conductor.md`: a Bot with the setting runs on its conductor.
- With `memory: false` the owner has said that the Bot's memory is not used, and a pinned memory is one of its memories. The list of tools is complete, and the tools for background jobs are tools.
- The setting is not built. Until the pull request that builds it merges, every Bot works as the earlier entries say.

## Evidence

- The maintainer's acceptance of the words of the setting, which says that eleven entries need an exception for such a Bot: https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8310655641
- Three more entries were found after that acceptance and are not in it: `2026-11-24-conductors-hand-work-to-sessions-and-engine-sub-agents-replace-spawn-run.md`, `2026-12-18-pinned-memory-is-on-by-default.md` and `2026-12-21-kas-background-jobs-graduate-from-feature-previews.md`. Their `Supersedes:` lines count once maintainer buluoray accepts them on the pull request that adds this entry.
- The words of the setting: https://github.com/kirodotdev/KiroCrew/pull/64075
- The list of the earlier entries, on that pull request: https://github.com/kirodotdev/KiroCrew/pull/64075#issuecomment-8306698710
