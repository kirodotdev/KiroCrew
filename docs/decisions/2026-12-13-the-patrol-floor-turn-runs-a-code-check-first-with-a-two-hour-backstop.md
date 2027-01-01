# A work-ledger patrol's quiet-floor turn runs a code check first, and a model turn comes only on a finding or after two hours

Summary: At a work-ledger watch's quiet floor a built-in code check runs first; the conductor's model turn is spent only when it finds something (stale, orphaned, overdue, undelivered, past or missing budget, a worker gone or not looping, a new report, any error) or after two hours with no delivered turn; probe wakes are unchanged (narrows the 2026-11-13 hourly active-check ruling).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-13

## Decision

At a work-ledger watch's quiet floor (10 quiet ticks, about 50 minutes) the gateway first runs a built-in code check (`kiro_crew.probes.ledger_floor_check`) and spends the conductor's model turn only when that check finds something (an open item stale, orphaned, pending overdue, with an undelivered report, past or missing its `budget: <N>m`, a worker-owned item whose worker is neither running nor looping, a `done` item whose worker session or loop is gone or failing, a worker report since the last delivered turn, or any error or missing fact), or when the watch has delivered no turn for two hours; the check itself still runs about hourly, every probe wake is unchanged, and this narrows, without reversing, the 2026-11-13 hourly active-check ruling of `docs/request-for-change/rfc-conductor-plan-review-hourly-check.md` §3.4.

## Why

- Over 56 hours of logs, 128 conductor patrol floor turns cost 587 credits; 105 of them only re-read an unchanged board and wrote nothing.
- The code check reads the same facts the floor turn's checklist reads (stale, orphaned, overdue, budget, worker liveness), so the hourly check stays hourly; only the model's part moves to "on a finding".
- A hard backstop outside the check bounds the cost of a defect in the check: no patrol goes more than two hours (plus one tick) without a model turn. The owner chose two hours over four: it halves the blind spot for about 17 more credits per 56 hours.
- Simulated on the same 56 hours: 128 floor turns become 82, about 201 credits saved; a stall no named check catches waits at most about 2 h 05 min.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/51865#issuecomment-7669928314 -- the maintainer's ruling, quoted from the conductor chat of 2026-12-13.
- `docs/request-for-change/rfc-conductor-plan-review-hourly-check.md` §3.4 and §9: the ruling this narrows.
