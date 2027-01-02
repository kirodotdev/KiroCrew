# Phase 0: what to settle before a new PR, and the squash

Moved verbatim from the kirocrew-prepare-pr `SKILL.md` core.

- **Issue and tier.** The PR's issue exists and has a tier (see *Issue first*).
  A `tier:T3`/`tier:T4` issue waits for `triaged` before you build. A user-visible
  feature, or a whole-PR diff (`refs/remotes/origin/<base>...HEAD`) over ~1k lines, also needs
  the maintainer's sign-off on the design **and the UI placement** first: an
  *unreviewed* large change is what turns into a twenty-round loop.
- **File overlap.** Check each file you touch against every open PR, paged, never capped (`references/ci.md`). If another open PR deletes or rewrites (>50% line delta) one of your files, STOP and ask which PR hosts the work.

## Phase 1 step 4: squash to one commit

4. **Squash to one commit** (`single_commit` only). Write the message (subject, then detail) to `$(git rev-parse --absolute-git-dir)/prepare-pr-commit-msg-<branch>.txt` (`/` as `-`; consumed), or pass `--squash FILE` (kept), then `python3 $SKILL_DIR/scripts/push_guard.py --base <base> --squash`. It commits the branch's **tree**, never an index, with hooks and signing. **0** → squashed; **40** → STOP, read stderr: commits ahead, all yours → its `--max-ahead N`, once; paths it did not commit → read each diff, name them after `--` only if all yours; **41**/**64** → follow the remedy; **2** → env.

## Phase 0 — Preflight (once)

**Settle these before opening a NEW PR** — rounds spent before them are discarded work:

- **Issue and tier**, sign-off for a user-visible or ~1k-line change, and
  **file overlap** with every open PR: `references/preflight-checks.md`. An
  overlap that deletes or rewrites one of your files is a STOP.

**Fork clone:** the scripts read the base from `origin`, which is your fork, so sync its `<base>` with upstream before preflight and each Phase 1 fetch (`CONTRIBUTING.md`).

Then `python3 $SKILL_DIR/scripts/preflight.py` → **0** proceed; **30** fix the
printed blocker (on a protected branch → `git switch -c <type>/<slug>`; gh not
authed → `gh auth login`); **2** fix env.

Then resolve the profile. **Re-check the base:** if the profile's `base_branch`
differs from the one preflight used AND the current branch equals that
`base_branch`, STOP — treat it exactly like the protected-branch blocker.

**The frozen goal** is the first body's `**Goal:**` line, `## Why it matters`
and `## Not a goal`. Write the goal you would defend on round 12; only the user
may edit it.
