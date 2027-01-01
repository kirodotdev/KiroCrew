# A worker's report that names a deliverable wakes its conductor whatever its status

Summary: A `work_report` may carry up to 10 `deliverables` (absolute paths or http(s) URLs); one that names any wakes the conductor whatever its status, back-to-back ones within the 10-second batch window fold into one wake, the worker is not interrupted, the rows stay on the item, and a plain `progress` report still wakes nobody.
Decided by: Zezhen Xu (CrysisDeu), maintainer
Date: 2026-12-17

## Decision

A `work_report` may carry `deliverables`, up to 10 absolute paths or http(s) URLs of files the person asked for; a report that names any wakes the conductor whatever its status (`progress` included), back-to-back ones within the 10-second batch window fold into one wake, the worker is not interrupted, the rows are kept on the item for `work_ledger_read`, and a plain `progress` report still wakes nobody.

## Why

- A file the person asked for, saved mid-task and reported with `progress`, sat unseen until the person asked again: videos at about 21:10 and screenshots at 23:35 on 2026-12-16, the second for 20 minutes.
- Asked whether this force-wakes the conductor, the answer was yes, but only for a report that names a deliverable.

## Evidence

- [Issue #54545](https://github.com/kirodotdev/KiroCrew/issues/54545), whose "Agreed fix" states this decision.
