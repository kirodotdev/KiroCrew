# A sub-agent card's collapsed tool-call row reads like the main chat's tool row

Summary: A Subagents card's collapsed Tool calls row shows the label the main chat's tool row gives the same call with no purpose, under the same "simplified tool names" setting (`Read handlers/x.ts`, `Run tests` for `cd website && npm test`); with the setting off it keeps the verbatim title, and the hover text and the opened row keep the full title.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

A collapsed row in a Subagents card's "Tool calls" list shows the label the main chat's tool row gives the same call when it has no purpose, under the same "simplified tool names" setting: for example `Read handlers/x.ts` for a `Read File` call, or `Run tests` for `cd website && npm test`. With that setting off the row keeps the verbatim title. The hover text and the opened row keep the full title.

## Why

- A collapsed row cut to one line did not say which file a `Read File` call read, and a long shell command showed its leading `cd`, so finding a call meant opening rows one at a time.
- Reusing the main chat's own label rules and setting is the smallest change, and it makes the two lists read alike.
- A focused full-height view of one run is not part of it: it is a new view that needs a maintainer's design sign-off first.

## Evidence

- The ruling: https://github.com/kirodotdev/KiroCrew/issues/55291#issuecomment-7843202406
- The issue: https://github.com/kirodotdev/KiroCrew/issues/55295
- The earlier ruling it follows: https://github.com/kirodotdev/KiroCrew/issues/52820#issuecomment-7822361139
