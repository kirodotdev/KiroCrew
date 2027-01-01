# A new Bot's Heartbeat is on from its first goal, and a Heartbeat wakes the model only when the Bot's state changed

Summary: A Bot made after this change has its Heartbeat turned on at its first goal save, and every Heartbeat runs the model only when the Bot's goals, work ledger reports, owner messages, due times or owed page work changed since its last wake.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2027-01-01
Supersedes: 2026-10-29-a-saved-goal-offers-the-heartbeat-in-plain-words.md (its last sentence, "The Heartbeat stays off until the user says yes", for Bots made after this change)

## Decision

- A Bot created through `POST /api/agents` after this change (not one that adopts a kept memory store) gets its Heartbeat turned on at its first goal save. A save from the Goals tab turns it on in the same write; a goal card already shows the Heartbeat box ticked, and an unticked box keeps it off. An owner who turns it off keeps it off. Bots made before this change keep their switch as it is. No goal, no wake.
- A Heartbeat runs the page refresh scripts as before, then wakes the model only when something changed since its last started wake: goal or milestone text, targets or links; a worker report in `WORK_WAKE_STATUSES`; the person-wait fingerprint; a new owner message; a `wake_at` or recheck time that passed; a Dashboard field that went out of date, or an upgrade hint. The Heartbeat's own writes (refresh scripts, `key_result_progress` readings, `dashboard_write`, its conductor writes) are not changes.
- The Heartbeat prompt tells the Bot to read `[CURRENT DATE]` against its items' `wake_at` and its promises.

## Why

- The owner asked for it: new Bots should work on their own without a setup step, and a Heartbeat should not spend a model turn when nothing changed (the point is to avoid waking too often and wasting credits).
- Most quiet wakes found nothing and ended with `nothing_to_do`; the gate skips them before the model runs, which is what makes default-on affordable.

## Evidence

- The maintainer's request of 2027-01-01 05:24 UTC, to be restated by the maintainer as a comment on the pull request that adds this entry (rule 4 of the README).
- `docs/request-for-change/rfc-crewmate-heartbeat.md` history row of 2027-01-01, § 3.2 "The wake gate", § 3.6, § 6.

This supersedes, for Bots made after this change, the product owner's (rayrayxu) 2026-10-15 default in `docs/request-for-change/rfc-crewmate-heartbeat.md` ("off, for every crewmate, new and existing", § 3.1, § 3.6, § 6), and the 2026-10-29 entry's last sentence ("The Heartbeat stays off until the user says yes") for those Bots. It also replaces § 3.2's rule that a wake with nothing changed still finds a next step that needs no one. The 2026-10-31 ruling (#26398, "a mate's heartbeat must always wake the mate") keeps its meaning for the thread: a wake that runs still loads the mate's closed DM thread; it no longer means a model turn on every interval.
