# The `monitor_start` call for the Phase 3 poll

Read from SKILL.md's Phase 3 step 5, exit **10**, before you arm the loop. SKILL.md
keeps the fixed arguments and the rules for them; this file holds the call itself.

**This `message` is the whole instruction a cycle gets.** It is re-injected
verbatim and each wake is a fresh turn, so a woken cycle knows only what is in
this string: a rule that lives in SKILL.md and not here does not reach the loop
at all. That is not theoretical — the in-flight guard below was once left
out, and a loop on a PR whose base kept moving rebased away a head that had
already gone green on every lane with auto-merge armed.

```
monitor_start(
  message="Check https://github.com/owner/repo/pull/123 with green_age.py "
          "--pr 123 then pr_status.py --reviewers gpt,opus. "
          "green_age 30: rebase and run the gates (related tests included) in a "
          "throwaway detached worktree. Green: do NOT push; move the "
          "branch to it and report it. Otherwise leave the branch "
          "where it is, so the next cycle still reads 30. A "
          "conflict or a red this PR causes: fix it, then push; a red also "
          "on origin/main follows When main is red. Do NOT push "
          "while the head still has queued or in_progress runs -- wait a "
          "cycle. Then post ONE comment starting with "
          "'Rebased: main moved in' and naming the files and both bases. "
          "pr_status 10: stay silent. Exit 20: read "
          "pr_findings.py and triage; a red main follows When main is red; "
          "once you have decided to change code, harvest the failing log and "
          "each reviewer lane's verdict (a cancelled lane never posts), then "
          "cancel that head's runs before editing, except the CI run of a held head "
          "(references/cancel-runs.md). "
          "Kiro Crew AI repairs MUST follow kirocrew-prepare-pr Review repair routing "
          "with model-pinned subagents, then parent verification and Phases "
          "1 -> 2 -> 3. Push only if authorized. Exit 0: Phase 4, arm "
          "auto-merge (omit when the merge is on hold), keep watching; "
          "on a conflict rebase, push, re-arm. "
          "Merged, terminal state, user stop, blocker or spent budget: "
          "report the outcome, overrides and open findings, then call "
          "autonudge_stop.",
  interval_secs=600, max_cycles=144, max_runtime_secs=86400, judge=False,
  banner="kirocrew-prepare-pr: polling PR #123")
```

Replace the example URL with the real one. Under a merge hold, rewrite the
`Exit 0` clause to `Exit 0: report review-ready and keep watching; do NOT arm
auto-merge` — the message is re-injected verbatim every cycle and outlives
the turn that heard the hold. A hold heard after arming goes in with
`monitor_update(message=...)` that turn (`references/rationale.md`). The loop
is gated: an unchanged PR costs no turn and any change wakes it.

One clause above is load-bearing and easy to lose when editing this call:

- **A STALE answer does not license a push into a running head, and never a
  cancel.** SKILL.md's no-push-while-runs-are-in-flight rule still holds, so
  a red re-check waits a cycle before it pushes. It ran in a throwaway
  worktree, so the branch still sits on the published head and the next
  cycle reads 30 again rather than a fresh 0. Cancelling the head's in-flight runs belongs to exit
  20, after a decision to change code — never to a re-sync.

Keep the whole call inside the host's argument budget (**3800 characters** on
the dashboard, counted across every argument, not just `message`). A longer call
is refused outright and nothing is armed, so a `banner` is not optional padding
here: it keeps the long `message` out of the per-cycle transcript row.
