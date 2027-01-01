# A background job runs for at most 2 hours and the number of running jobs is not limited; memory is the backstop

Summary: A Kiro Agent background job, a server included, runs for at most 2 hours and is then stopped by Kiro Crew; the number of running jobs is not limited, and memory is the backstop.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-26

## Decision

A Kiro Agent background job, a server included, runs for at most 2 hours and is
then stopped by Kiro Crew; the number of running jobs is not limited, and memory
is the backstop.

## Why

- A count says nothing about load: many small jobs are harmless, and one big one
  can fill the computer's memory. A stop for memory acts on what does the harm.
- With no run-time limit a forgotten job runs on for as long as the gateway runs:
  it holds its memory, and its chat stays busy and is never recycled.
- It replaces two lines of `docs/request-for-change/rfc-crew-background-jobs.md`
  (Revision 2): ruling 5's "No maximum run time" and the limit of 20 running jobs
  per gateway. Neither was recorded as an entry, so this entry supersedes no file.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/60298 -- Bolin's decision.
