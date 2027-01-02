# A script that is both a saved hook and an agent spec hook puts its output in the prompt once

Summary: When Kiro Crew fires an agent spec's own hooks and, on AgentSpawn or UserPromptSubmit, a saved Hooks-page hook with the identical command string already exited 0 with output, the spec copy is skipped for that event; every other event still runs both copies, and the same script named another way still runs twice.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

When Kiro Crew runs an agent spec's own hooks itself (an autoimported
`~/.kiro/hooks` script on KAS, claude or codex, for example) and, on AgentSpawn
or UserPromptSubmit, a saved Hooks-page hook with the identical command string
already exited 0 with output, the spec copy is skipped for that event. On every
other event both copies still run, and the match is the literal command string,
so the same script named another way still runs twice.

## Why

AgentSpawn and UserPromptSubmit output goes into the prompt, so a second copy
there is the same text sent twice. The saved hook is the copy Kiro Crew runs on
every backend and the one the Hooks page records. A spec copy still runs when
the saved one gave no output, because then nothing was injected. On PreToolUse,
PostToolUse and Stop the two copies get different input, and the result can
block a tool call, act on the tool's output or start another turn, so skipping
one could change what happens.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42555#issuecomment-7246342755
- https://github.com/kirodotdev/KiroCrew/issues/42555
