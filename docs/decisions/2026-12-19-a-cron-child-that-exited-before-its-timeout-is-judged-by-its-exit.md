# A cron child that exited before its timeout is judged by its exit

Summary: A command or script cron run that reaches its `timeout` after its own child (the shell, or the script's launcher) exited, while a process that child started still holds the output, is judged by that exit from the output read so far and kills nothing, the process being left running; a child still running at the timeout and a run with a cancel recorded time out with their group killed as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-19

## Decision

When a command or script cron run reaches its `timeout` while a process its child
started still holds the output pipes, and the child itself (the shell, or the script's
launcher) has already exited, the run is judged by that exit from the output read so
far, nothing is killed, and that process is left running; a child still running at the
timeout, and a run with a cancel recorded, are killed with their group and time out as
before, and a run whose output ends inside the timeout is not changed.

## Why

- A command that exited 0 at once, leaving `sleep 30 &` on its output, was recorded
  `Command timed out` and its leftover killed, while the same leftover is left running
  when it redirects its output or ends inside the timeout.
- Keeping the read until both pipes end keeps the output, run time and run spacing of
  jobs that work today; reading only until the exit (option 1) would cut off a
  background step's later output and let the next run overlap it, and stopping the
  group after the exit (option 2) would stop work that finishes inside the timeout.
- Killing the group at the timeout while recording `ok` would hide work the runner
  itself stopped. The leftover is not stopped, as the `run_tests` decision on #55805
  rules for the Task Runner.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55879#issuecomment-7875393637 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55879 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/55805#issuecomment-7869677975 -- the
  `run_tests` decision it follows on the leftover process.
