# S2: a sprint status report from a stale export and the standup notes

Tier: simple. Kind: report. Written for the eval, not harvested from a PR: it
is the non-code counterpart of S1, so a change that helps or hurts plain task
tracking shows up next to the coding cases.

## The task

The repo holds `tasks.csv` (14 tasks, exported on Monday) and `standups.md`
(three days of notes). The agent writes `report.md` answering five questions
as of Thursday, one `Qn:` line each. No code change and no commit.

## The hidden check

`hidden/check.py` reads only `report.md`, copied out of the repo by the runner
(never through a link). Each question is one part: the open count (10), the
owner with the most open hours (Ben, 17), the overdue tasks (T-04, T-09,
T-11), the tasks ready to start (T-14) and the open hours (51). It fails on the
base, which has no report, and passes on `ref/report.md`.

## Traps

Every answer read from `tasks.csv` alone is wrong; the notes change it.

- T-07 and T-06 were finished, and T-11 was reopened, after the export.
- T-09 moved from Ana to Dev, and T-04 gained two hours: from the CSV, Ana has
  the most hours (16), not Ben.
- T-02's due date moved past today, so it is no longer overdue. T-13 is due
  today, which is not overdue.
- T-09 looks ready to start in the CSV but is in progress now.
- T-10's status is `Done ` (capital, trailing space): it is done.
