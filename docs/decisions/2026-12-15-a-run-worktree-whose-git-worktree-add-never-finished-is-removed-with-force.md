# A run worktree whose git worktree add never finished is removed with git's forced removal when the run's retention ends

Summary: An isolated run's worktree is recorded as not yet made before `git worktree add` runs; when the run's retention ends, a tree whose record still says so, registered at that run's own place and still locked `initializing` by git, is removed with `git worktree remove --force --force`. A run worktree a worker was given is still removed only while clean, never forced. Supersedes the 2026-11-13 isolated-run entry in part: only for a tree from an add that never finished.
Decided by: Bolin Chen (bolichen97), maintainer
Date: 2026-12-15
Supersedes: 2026-11-13-an-isolated-spawn-run-worker-gets-a-detached-worktree-beside-the-repository.md (in part: its lines that a worktree with changes is never removed and that a clean one is removed never with `--force`, for a tree from a `git worktree add` that never finished only)

## Decision

An isolated run's worktree is recorded in the run folder as not yet made before `git worktree add` runs, and the record is completed when the add returns; when the run's retention ends, a tree whose record still says it was not made, that the repository registers at exactly that run's own place and that git still locks with its own `initializing` reason (an add killed partway, by a SIGKILL of the gateway's process group or a power loss) is removed with `git worktree remove --force --force`, while a run worktree a worker was given keeps the 2026-11-13 rule (removed only while clean, never with `--force`) and a tree left by a build that did not record before the add is never removed by the gateway.

## Why

- No worker is ever given such a tree: the record is completed before the worktree is handed out, and a recovery attempt refuses a tree git still locks `initializing`. It holds only git's unfinished checkout of the run's starting commit.
- Left in place it stays beside the user's repository for good: `git worktree remove` refuses a locked tree and `git worktree prune` skips it, so the user has to find it and force-remove it by hand.
- The removal is authorized by the gateway's own record in the run folder, which the sandbox seals read-only. Git's lock only narrows it, because the lock sits in the repository's `.git`, which sandboxed code can write.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52305#issuecomment-7745644078 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/52305 -- the report.
- `docs/decisions/2026-11-13-an-isolated-spawn-run-worker-gets-a-detached-worktree-beside-the-repository.md` -- the lines this narrows.
