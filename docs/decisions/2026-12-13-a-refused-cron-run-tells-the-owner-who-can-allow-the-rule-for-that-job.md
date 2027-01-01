# A cron run a deny rule refuses tells the owner, who can allow that rule for that job

Summary: A cron run a turned-on deny rule refuses still refuses the call and tells the owner (bell, plus the job's channel) with the job, rule and command; for a rule a person may override, the job's Schedule entry offers Always allow for this job, Allow once and rerun now, and Dismiss, and lists allowed rules with Remove; owner only, audited, other jobs unaffected; floors, pins and self-guard rules are never offered.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-13

## Decision

When a deny rule the owner turned on refuses a call in a cron run, the run still refuses it, and the owner gets one notification per job and rule (the bell, plus the job's own channel when it has one) naming the job, the rule and the command; for a rule a person may override (not a floor, a governance pin, a self-protection or credential rule, or the root and home wipe floor) it links to the job on the Schedule page, which offers "Always allow for this job", "Allow once and rerun now" and Dismiss, and lists the job's allowed rules with Remove; only the owner can answer, each add and remove and each waived call writes an audit row, other jobs are unaffected, and unattended irreversible cloud commands, sub-agents and background turns are unchanged.

## Why

- The owner's words, on 2026-12-13: cron jobs are unattended, and a job should not break silently because nobody clicked approve, which pushes people to turn on YOLO.
- A refusal with no override card (a floor, a pin, a self-guard rule) stays refused in every mode, as the 2026-12-12 YOLO held-rules entry records; this entry offers nothing for those rules.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50546#issuecomment-7680217032 -- the maintainer's ruling, restated on the issue.
- `docs/decisions/2026-12-12-yolo-also-answers-the-held-override-rules.md`: the rules that are never offered.
