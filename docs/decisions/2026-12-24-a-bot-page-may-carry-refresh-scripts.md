# A Bot's page may carry refresh scripts

Summary: A Bot's Dashboard package may carry up to four refresh scripts the gateway runs, each off until the owner turns it on in Schedule, running only the bytes its file's hash names.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-24

## Decision

A Bot's v3 Dashboard package may carry up to four `refresh` scripts of its own, which the gateway runs on a schedule and on each Heartbeat, where a new or changed script stays off until the owner turns it on in Schedule and a script runs only the bytes whose hash names its file.

## Why

- Bolin's ruling, quoted from the pull request: "**Q1: yes.** The gateway may run refresh scripts a Bot wrote for its own dashboard page, as described: a new or changed script starts off until the owner turns it on in Schedule, and the file hash is checked before each run, so a changed file does not run."
- A page's data went stale between turns, and the only fix was a timed model wake.
- This departs from two RFC lines: `rfc-crewmate-dashboard-upkeep-skill.md` §4.3 ("a user template or a v3 package is declarative and carries no code") and `rfc-crewmate-dynamic-dashboard.md` ("the gateway still runs no agent-authored code"). #57869 updated their text and added `rfc-crewmate-heartbeat.md` § 3.8 for the Heartbeat steps.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/54907#issuecomment-8013897819 -- Bolin Chen's maintainer decision on Q1.
- https://github.com/kirodotdev/KiroCrew/pull/57869 -- the RFC text updates, merged before this change.
- https://github.com/kirodotdev/KiroCrew/pull/54907 -- the first change that carried it, split into smaller pull requests by Bolin's yes.
