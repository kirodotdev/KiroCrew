# Sensitive Change Review gates only the OS sandbox and its own files

Summary: Sensitive Change Review gates only `src/kiro_crew/sandbox*.py` and its own files; the rest of the security surface is read by the AI review lanes, Security Scope Review and the denial differential.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22

## Decision

`SENSITIVE_GLOBS` holds the minimum set: `src/kiro_crew/sandbox*.py`, the
Sensitive Change Review workflows, its checker and `agent_signoff.py`; the command
floor, tool gates, secret scrubbing, redaction, security posture and the
computer-use gate leave the list.

## Why

- The owner's request, 2026-12-22: narrow Sensitive Change Review to the minimum.
- The OS sandbox is the enforcement point the agent cannot talk past
  (AGENTS.md, Keystone). The paths that leave the list are still read by the AI
  review lanes, Security Scope Review (the command floor) and the denial
  differential, and a deletion on any of them still keeps its whole body in the
  review diff (`KEPT_BEYOND_THE_GATE_LISTS` in `.github/scripts/review_diff.py`).
- The gate's own files stay, so a change to what the gate accepts is itself
  recorded.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57295#issuecomment-7973996324 --
  the owner's words, restated on the pull request that adds this entry.
- https://github.com/kirodotdev/KiroCrew/issues/57293 -- the issue.
