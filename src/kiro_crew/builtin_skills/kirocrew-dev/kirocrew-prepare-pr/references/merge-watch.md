# Phase 4: watch to merge, report, escalate

Moved verbatim from the kirocrew-prepare-pr `SKILL.md` core.

## Phase 4 — Land it

**Keep the same loop running until the PR merges** (24-hour budget):

- **Conflict** → Phase 1 rebase, related tests, push with the lease, then
  re-arm auto-merge — a push clears it and may dismiss approvals; check the
  approval names the new head and say so when it does not.
- **Behind base, no conflict** → the exit-30 rule: a green re-check pushes nothing.
- **A new red** after the base moved → triage it as Phase 3 exit 20.
- **Merge queue ejection** (once the queue is on) → read the group's failing run,
  fix it, or rerun it once after *Before you rerun a red test*, then re-arm.
- **Merged** → report and call `autonudge_stop`.

**Report** on the converged turn: the full PR URL, one-line status, commit SHA,
whether auto-merge armed or why not, **every override** (lane, span, SHA,
reason), every red-main fix PR opened, and any Low/nit left on purpose **plus
how each was answered**.

**Escalate** only on the four pause reasons under "Iteration budget", or on a spent
budget with the PR still open. Hand over: what is red and why, unresolved
Critical/High, the `pr_status.py` and `--rounds` output, and the PR's full URL.
