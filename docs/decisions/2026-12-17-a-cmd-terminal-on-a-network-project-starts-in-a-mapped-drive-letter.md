# A cmd terminal on a network project starts in a mapped drive letter's spelling of it

Summary: On Windows a cmd terminal on a network (UNC) project starts in the drive-letter spelling of the same folder when a drive letter of the session is already mapped to a folder that contains it; with none it keeps the notice, Kiro Crew maps no letter, and other shells are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17

## Decision

On Windows, when a drive letter of the logon session is already mapped to a folder that contains a network-share (UNC) project, a cmd terminal on that project starts in the drive-letter spelling of the same folder; with no such letter it keeps the notice that cmd may not have started in the project, Kiro Crew never maps a letter for a terminal, and other shells are unchanged.

## Why

- cmd.exe refuses a UNC working directory and starts in its system folder, so a cmd terminal on a share project opened outside the project.
- A drive letter already mapped to the share names the same folder over the connection it already holds; reusing it leaves nothing mapped and does not depend on the terminal's exit.
- Mapping a letter for each terminal (`cmd /k pushd`, or mapping and removing one at teardown) was rejected: it changes the user's machine and leaves a letter mapped when the terminal or the gateway ends early.
- The comparison is on whole folder names, so a letter mapped to a sibling folder is not used.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52761#issuecomment-7821948311 -- the maintainer decision, stated on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/52761 -- the report.
- https://github.com/kirodotdev/KiroCrew/pull/52973 -- the notice this keeps for a project with no mapped letter.
