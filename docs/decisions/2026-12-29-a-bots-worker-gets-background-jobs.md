# A Bot's worker gets background jobs

Summary: A Bot's worker does the ready work while a slow result is pending, as the other kinds of session do, so it gets background jobs too: only while its Bot and its own chat are both in Trust and the Shared Crew preview is off, with no approval card added (supersedes, in part, the 2026-12-17 entry on a Bot's job turn)
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-29
Supersedes: 2026-12-17-a-bots-job-turn-asks-nobody.md (in part: a Bot's worker gets no jobs)

## Decision

A Bot's worker does the ready work while a slow result is pending, as ordinary chats, sub-agents, conductors and their workers, Bots and cron jobs do, so it gets KAS background jobs too.

Two rules go with it, and the owner agreed to both:

1. The worker gets jobs only while its Bot and its own chat are both in Trust, and only while the Shared Crew preview is off. A worker's chat on Normal gets none, and neither does one a person puts on Trust while its Bot is in another mode.
2. In the turn a job's end starts, a request that Trust cannot answer, such as a dangerous cloud command, is declined with a notice and without a card. No approval card is added or shown more often.

## Why

- The owner asked for the same behaviour in all these kinds of session and gave the agent the choice of the mechanisms. A Bot's worker was the only one of them with no background jobs, so it held its turn on every slow command.
- Without Trust, jobs would take something away: the step after a slow command shows a card to the owner today, and in a job turn it would be declined. Under the Shared Crew preview a job turn of a Bot's worker takes no Trust or YOLO, so it is the same there.
- Trust leaves some cards unanswered (a dangerous cloud command, a denied command, a limit the Bot holds, a push to a protected branch), and a job turn declines those with a notice.
- Only the owner adds an approval card (`2026-12-22-only-the-owner-adds-an-approval-card.md`), so a card in the job turn was not an option here.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/62525 -- the owner's request and, apart from it, what the agent chose. An agent posted it from the owner's account and says so in it; the owner did not write it.
- https://github.com/kirodotdev/KiroCrew/pull/62560#issuecomment-8203884341 -- the owner's yes to the two rules.
