# A sub-agent card's tool-call row opens to show the call

Summary: Every Subagents card's Tool calls row opens in place to its full title; on a `spawn_run` card it also shows the call's input, result, status (a call that did not complete is marked on its collapsed row) and duration, sent as `subagent_tool_result` to the open panel only, redacted and bounded (newest 50 calls, 2,000 / 4,000 characters), kept with a persistent run and read back as `tool_calls` by `GET /api/spawn/{id}`.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17

## Decision

Every row in a Subagents card's "Tool calls" list opens in place to show its full title, and on a `spawn_run` card the opened row also shows the call's input, result, status (a call that did not complete is marked on its collapsed row) and how long it ran, sent when the call finishes as `subagent_tool_result` to the open panel only, redacted and bounded (the newest 50 calls, 2,000 characters of input, 4,000 of result), kept with each persistent run and read back by `GET /api/spawn/{id}` as `tool_calls`.

## Why

- A row cut to one line and a bare tool name did not tell which file, which command, or whether the call failed.
- The ruling chose live fields that work for every harness over a transcript reader, as the smallest change that tells those three things.
- A focused full-height view of one run and a shaped summary line are not part of it: the view needs a maintainer's design sign-off first.

## Evidence

- The ruling: https://github.com/kirodotdev/KiroCrew/issues/52820#issuecomment-7822361139
- The answer it follows: https://github.com/kirodotdev/KiroCrew/issues/52820#issuecomment-7793136818
- The request: https://github.com/kirodotdev/KiroCrew/issues/52820
- The related open pull request, whose frame name and caps this keeps: https://github.com/kirodotdev/KiroCrew/pull/20034
