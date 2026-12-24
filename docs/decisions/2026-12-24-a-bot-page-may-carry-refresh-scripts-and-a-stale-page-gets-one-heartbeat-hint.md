# A Bot's page may carry refresh scripts, and a stale page gets one Heartbeat hint

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-24

## Decision

A Bot's v3 Dashboard package may carry up to four `refresh` scripts of its own, which the gateway runs on a schedule, on each Heartbeat and from the Refresh data button, where a new or changed script stays off until the owner turns it on in Schedule and a script runs only the bytes whose hash names its file; and on a Heartbeat, a Bot whose page in force has hand-written fields that go stale gets one hint to move them to a new page version, at most once per page version. The page's declared summary fields ship with it: each Heartbeat and each refresh record the page takes in schedule them, and a summary calls the `background` model only when its input data changed, at most once every 10 minutes.

## Why

- Bolin's ruling, quoted from the pull request: "**Q1: yes.** The gateway may run refresh scripts a Bot wrote for its own dashboard page, as described: a new or changed script starts off until the owner turns it on in Schedule, and the file hash is checked before each run, so a changed file does not run." and "**Q2: yes.** On Heartbeat, a Bot whose page still has hand-written fields that go stale gets one hint to move to the new page version, at most once per version."
- Bolin's earlier ruling on the summary fields: "#54939's model-written summary fields were merged into this branch on purpose and ship with this PR."
- A page's data went stale between turns, and the only fix was a timed model wake.
- This departs from two RFC lines: `rfc-crewmate-dashboard-upkeep-skill.md` §4.3 ("a user template or a v3 package is declarative and carries no code") and `rfc-crewmate-dynamic-dashboard.md` ("the gateway still runs no agent-authored code"). #57869 updated their text and added `rfc-crewmate-heartbeat.md` § 3.8 for the Heartbeat steps.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/54907#issuecomment-8013897819 -- Bolin Chen's maintainer decision, Q1 and Q2.
- https://github.com/kirodotdev/KiroCrew/pull/54907#issuecomment-7971516361 -- Bolin Chen's maintainer decision on the summary fields.
- https://github.com/kirodotdev/KiroCrew/pull/54907 -- the change that ships it.
- https://github.com/kirodotdev/KiroCrew/pull/57869 -- the RFC text updates, merged before this change.
