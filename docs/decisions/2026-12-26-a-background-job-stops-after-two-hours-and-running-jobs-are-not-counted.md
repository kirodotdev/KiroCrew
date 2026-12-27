# A background job stops after two hours, and running jobs are not counted

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-26

## Decision

A KAS background job runs for at most 2 hours, a server included. Kiro Crew stops one still running 2 hours after it became a job (`stop_reason: job_time_limit`) and says why in the chat, on the job's row and in a native Slack thread. The number of running jobs is not limited. Memory is the backstop.

## Why

- A forgotten server or a loop that never ends held its chat open for good, because a job had no maximum run time.
- The cap of 20 running jobs per gateway stopped the 21st job the moment it started, whatever chat it belonged to and however small it was: on a 16 vCPU, 61 GiB host, 24 small jobs started together ended as 20 running and 4 stopped with `job_cap`.
- It replaces owner ruling 5 ("No maximum run time") and the 20-job cap in `docs/request-for-change/rfc-crew-background-jobs.md`. What happens when jobs use up the memory is #60297.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/60298 -- the ruling, stated on the tracking issue.
- `docs/request-for-change/rfc-crew-background-jobs.md` -- the design record.
