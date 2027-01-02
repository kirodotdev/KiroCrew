# KAS background jobs graduate from Feature previews and are on by default

Summary: KAS background jobs leave Feature previews and are on by default in every chat kind that got them with the preview on (a stored switch is ignored); the Auto background switch stays and moves to Settings > Chat > Advanced
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-12-17-kas-background-jobs-reach-worker-and-conductor-chats.md (in part: the Feature Preview and its default off; which chats get jobs and every rule for them stand), 2026-12-17-a-bots-job-turn-asks-nobody.md (in part: the Feature Preview condition; every approval rule stands), 2026-12-21-a-bots-chat-draws-the-background-tasks-bar.md (in part: the Feature Preview condition; what the bar draws stands)

## Decision

KAS background jobs (`kas_background_jobs`) leave Settings > Developer > Feature previews
and are on by default: there is no switch, and a stored switch, `true` or `false`, is
ignored and dropped on the next save. Every chat kind that got jobs with the preview on
gets them now, as it did then: a person's own plain dashboard chat, a dispatched worker,
a conductor, a Bot's own thread on its conductor agent, a native Slack thread, a model
cron run and a `spawn_run` sub-agent. The other gates stay as they were:
`agent.agent_started_turns` (on by default), an engine that offers the job methods, and
the chat kind. The Auto background switch (`agent.kas_auto_background`, "Move long
commands to the background automatically") stays, and moves to Settings > Chat >
Advanced, where settings search opens it.

## Why

- The maintainer ruled that once a real-host check on main passed, background jobs
  graduate: on by default and removed from Feature previews. The check passed on main
  `566c7aafb8ac`.
- That check did not cover native Slack threads (the test host had no Slack app). They
  graduate with the rest, since the ruling covers the feature as a whole and their path
  was on with the preview before.
- An LTS build read every preview as off, so it had no jobs. With the preview gone it has
  them like every other build; the ruling names no edition, and nothing else in the
  feature is tied to one.
- The Auto background switch was drawn only under the preview's own row. With that row
  gone it needs a place that is always drawn, and it sets how a chat's turns run, so it
  sits beside the turn time limit.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56522 -- the issue that records the
  ruling and the real-host result.
