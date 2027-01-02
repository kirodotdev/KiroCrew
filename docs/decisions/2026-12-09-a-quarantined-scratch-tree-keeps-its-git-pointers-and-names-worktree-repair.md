# A scratch tree moved into the quarantine keeps the paths git stored in it, and the move names `git worktree repair`

Summary: When the scratch sweep moves a tree into `.quarantine`, it does not rewrite the paths git stored for the linked worktrees in it; the move line in the gateway log and the troubleshooting guide name `git -C <repository> worktree repair <worktree>` instead.
Decided by: Bolin Chen (bolichen97), maintainer
Date: 2026-12-09

## Decision
When the scratch sweep moves a tree into `.quarantine`, it does not rewrite the paths git stored for the linked worktrees in it; the move line in the gateway log and the troubleshooting guide name `git -C <repository> worktree repair <worktree>` instead.

## Why
Rewriting those paths inside the quarantine would break moving the directory back under its original name, which works with no repair; a directory moved out of the quarantine would still need the repair; and the sweep would write into trees that can hold the only copy of unpushed commits. The repair command reconnects a moved worktree and its repository in both directions, wherever the directory ends up.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/47678#issuecomment-7555221091 (this ruling)
- https://github.com/kirodotdev/KiroCrew/issues/47678 (the report)
- https://github.com/kirodotdev/KiroCrew/pull/47739 (the path rewrite this ruling declines)
