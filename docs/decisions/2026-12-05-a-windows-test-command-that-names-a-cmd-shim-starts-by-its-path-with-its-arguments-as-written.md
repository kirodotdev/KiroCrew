# A Windows test command that names a .cmd shim starts by its path, with its arguments as written

Summary: On Windows, a Task Runner `taskrunner.test_command` whose bare program does not start and is a `.cmd` or `.bat` file on `PATH` (npm's `npm.cmd`) runs again by that file's full path through the same sandboxed spawn, its arguments reaching `cmd.exe` as written with no extra quoting and no refusal; a command that starts by name is never looked up.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-05

## Decision

On Windows, when the Task Runner's `taskrunner.test_command` names a bare program that does not start (CreateProcess adds only `.exe`), Kiro Crew looks the name up on `PATH` and, if it is a `.cmd` or `.bat` file such as npm's `npm.cmd`, runs the command again with that file's full path through the same sandboxed spawn. The arguments reach `cmd.exe` as written: no extra quoting and no refusal. A command that starts by name is never looked up or changed.

## Why

- `["npm", "test"]` is the natural value for a JavaScript project, and it then works as it does in the person's terminal, without anyone rewriting it.
- Only a command that cannot start today changes. Resolving every bare name first was not chosen: CreateProcess finds a program in the interpreter's own folder and the system folders before `PATH`, so a lookup on `PATH` alone could swap in a different program for a command that works now.
- No quoting layer and no character check: the program and its arguments both come from the person's own `taskrunner.test_command`, the same place that already picks the program, so `cmd.exe` reading the arguments gives nothing that writing `["cmd", "/c", ...]` in the same setting does not already give. A check on the arguments would refuse ordinary commands.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/47645
- https://github.com/kirodotdev/KiroCrew/issues/47645#issuecomment-7436283347
