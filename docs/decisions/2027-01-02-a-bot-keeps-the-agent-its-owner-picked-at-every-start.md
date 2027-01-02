# A Bot keeps the agent its owner picked at every gateway start

Summary: A Bot whose agent (`kiro_agent`) its owner changed is not moved onto the conductor at a gateway start, through any number of restarts and upgrades; a Bot nobody changed still moves (supersedes the 2026-10-28 and 2026-11-15 entries, in part).
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2027-01-02
Supersedes: 2026-10-28-every-crewmate-on-a-user-level-agent-moves-to-the-conductor.md (in part: only that the startup migration also moves a Bot whose agent its owner changed)
Supersedes: 2026-11-15-every-bot-thread-tracks-its-work-in-the-ledger.md (in part: only its case N5, whose list of Bots that stay where they are gains a Bot whose agent its owner changed)

## Decision

The startup migration does not move a Bot whose agent its owner changed: the Bot keeps that agent at every later start.

- A change by an app, by a Bot or by Kiro Crew itself is not the owner's.
- A Bot with no record of an owner's change moves as before, one from before the record existed included.

Everything else in both entries stands: which other Bots move, what moves with them, what is withheld, what the one notice says of restrictions, and every other case of the 2026-11-15 table.

## Why

- The owner decides which agent a Bot runs, and maintainer buluoray decided on 2027-01-02 that this decision lasts through a gateway start.
- The 2026-11-15 entry repeats the 2026-10-28 rule in its case N5 and lists the Bots that stay. The same decision adds one Bot to that list.

## Evidence

- The maintainer's decision: https://github.com/kirodotdev/KiroCrew/issues/64124#issuecomment-8311050182. An agent posted this record from the maintainer's account and says so in it.
- What the change should do: https://github.com/kirodotdev/KiroCrew/issues/64124
