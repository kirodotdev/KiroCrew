# Time budget: where the hours go, and when to stop

Read from SKILL.md's Phase 2 before the first local round, and again at the start
of any round that begins more than two hours after the last push (before the
first push: after the work began). Each rule names the loss it came from. The
figures are from pull requests in this repository.

State three numbers at the start of every round: hours since the work began,
pushes so far, and reds on the remote head. A round that starts more than two
hours after the last push, or after the work began when nothing is pushed yet,
ends in a push once no Critical/High is open, or in a cut (below), never in
another local round.

## Local rounds: three passes, then cut

A pass is the gates, then a review of the current commit, then the amend that
answers it. Pass 1's review is step 2: the full local review, one subagent per
profile reviewer. Step 2 runs again on the final head before every push.

- Run Phase 0's file-overlap scan before pass 1, not just before the push. One
  change spent three passes on a rule that another open PR already owned; the
  scan found it only at the end, and those passes were discarded.
- Passes 2 and 3 review with step 3's focused verifier on the fix diff: the
  original blockers plus the before and after SHAs. The head you push still gets
  a full step 2 round, within the cap of 3. The last amend, a cut
  included, gets that verifier too before `REVIEWED_SHA` is set; that
  verification is not a fourth pass.
- A fresh whole-diff review after each fix, rather than once per push, returns new
  Medium advice every time and does not converge. One change spent 18 such rounds and 9.5 hours before
  its first push.
- Push as soon as a pass ends with no open Critical/High. CI reads what the local
  lanes do not (the full suites, the lanes a local run skips, its own prompts), so a
  clean head that stays local is findings you have not seen yet.
- Run the profile's `gates[]`, never a hand-picked list of test files, and fix every
  failure it prints before you run it again: one fix per run is the loop this gate
  ends. The gate's
  own selection (tests that reference a changed file, names a facade re-offers,
  and the tree-scan tier of whole-tree guards) is what reaches the inventory and
  contract tests that fail on a file they never name. A hand-picked list skipped
  five of them on one PR. With the AI review hold on, CI skips its test shards
  while an AI lane's verdict is BLOCK, so each of those reds showed one whole
  round late.
- At the end of pass 3 with a verified Critical/High still open, do not start
  pass 4. Take the first that holds:
  1. It is a security, data-loss, corruption or crash defect in code this PR
     adds or changes: keep fixing, one focused verifier per fix.
  2. Otherwise take the mechanism that carries it out of this PR (question 3,
     *remove*), open an issue for it, and push what is left.
  3. The frozen goal does not survive that cut: this is the pause reason "every
     option breaks the frozen goal". Name the cut you would make.

## CI rounds: the second finding in one mechanism

One CI review round costs about 35 minutes: the push, the lane's run, the read.
One PR took 11 of them. Its freshness test and its wait test were each spelled at
several call sites, and a retry of a deferred notice kept producing new cases.

On the **second** finding in one mechanism, in any file or span, before you edit:

1. **One predicate.** List every site that spells the same condition and make
   each call one function. The sweep entry (`seam-protocol.md`) lists them.
2. **Price the deletion.** Name the part that keeps producing findings: a
   deferral, a retry, a cache, a second writer. If the goal survives without it,
   delete it; a deleted mechanism has no next spelling.
3. **The third fix is the Strategy switch** (`seam-protocol.md`): remove,
   narrow or defer, in that order, and never defer a security, data-loss or
   corruption class. Count the fixes by mechanism yourself: `--rounds` counts by
   span (one path, one lane), so a mechanism spread over several files reads low.

Cut a repair subagent's change back to the finding before you verify it: drop
every exclusion, flag or branch the finding did not ask for. An exclusion with
no bound of its own is the next round's finding.

## A value that changes meaning

When the diff changes what a value means (a default that becomes `0` for "no
limit", a sentinel, a unit), every reader of that value is in the class, and the
base gains readers while the PR waits. Grep every reader on a fresh
`refs/remotes/origin/<base>`, new ones included, at three moments: before the first push, whenever
`green_age.py` reports that the base moved in this PR's files, and right before
the merge. With auto-merge armed GitHub lands the head with no further turn, so
"right before the merge" means before `enable_automerge.py`, and again on every
wake while it is armed. A reader that still assumes the old meaning turns the
base red after the merge, and the fix PR then blocks every other PR on it.

## Waiting on someone else

- **Never stop the loop to wait for a person.** While the next step is someone
  else's (an approval, a sign-off, another PR's merge), the loop stays armed and
  reads that thing every cycle, so you act in the cycle it lands. Asking to be
  told when it merges left one PR idle for two hours after its base was ready.
- **A PR that waits on another PR watches that PR too**: a stack's lower layer,
  a red-main fix. When it merges, sync in the same cycle.
- **The merge ends the loop.** Report and stop in that wake. Do not hold a turn
  open for the base's own CI: one loop waited 50 minutes on a queue that had not
  started. A red base is found by the next PR's checks (`main-red.md`).
- **A push voids what a person gave the old head**: it resets the
  `Sensitive Change Review` record and every SHA-pinned override, and may
  dismiss approvals. Ask for them on the head you expect to merge. While the
  head still changes, spend the time on the reds, not on records the next push
  voids.
