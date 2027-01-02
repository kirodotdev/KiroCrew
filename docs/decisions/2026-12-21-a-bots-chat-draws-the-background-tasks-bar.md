# A Bot's chat draws the Background tasks bar, without links into the chat page's panel

Summary: With the `kas_background_jobs` preview on, a Bot's chat on the Members page draws the Background tasks bar with each job's Stop, Stop all and Hide, without the links into the chat page's side panel or the wake-pause notice; supersedes the messages-only entry in that part.
Decided by: Bolin Chen (@bolichen97), maintainer
Date: 2026-12-21
Supersedes: 2026-10-09-crewmate-chat-draws-messages-only.md (in part: the Background tasks bar)

## Decision

With the `kas_background_jobs` preview on, a Bot's chat on the Members page draws the Background tasks bar above its composer while the Bot has a background job, as any chat does: each job's row with its Stop, Stop all, and Hide (the Members page's own side panel lists the jobs in its Background tasks view, whose Show in chat brings the bar back). It leaves out View output, All tasks and the approval link: they open the chat page's side panel, which the Members page's panel does not follow. It draws no runtime notice (the wake-pause notice). The dashboard's own errors about the bar (a list that could not be read, with Retry; a Stop that failed) still show, with no Ask the agent hand-off, which would leave the page and drop a staged quote. Everything else in the superseded entry stands.

## Why

- A Bot's thread can start background jobs (2026-12-17-a-bots-job-turn-asks-nobody.md), and the cancel route already stops them for the Bot's slot. With no bar, the person had no way in the Bot's chat to stop a job the Bot started.
- The bar is a control the person acts on, not the runtime talking to the agent, which is what the superseded entry keeps out. Its runtime notice is left out for that reason; an error about the person's own read or Stop is kept, since without it the bar or a Stop would fail silently.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56421 -- the report (item 3) this entry answers.
