# A second request to the desktop agent waits, and one Stop ends all

Summary: For everyone and without a setting, a second request to Ask Kiro Crew's desktop agent, sent while one is running or right after a Stop, waits and starts by itself when the one before has ended, instead of being answered with 409, and one Stop ends the running request and all that wait.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

For everyone and without a setting, a second request to Ask Kiro Crew's desktop agent, sent while one is running or right after a Stop, waits and starts by itself when the one before has ended, instead of being answered with 409, and one Stop ends the running request and all that wait.

## Why

- The owner's answer, 2026-12-31: "同意" (agreed), to this question (translated): "While Ask Kiro Crew is still busy, or right after you pressed Stop, the next thing you say is refused today. The change takes it first, and it starts by itself when the one before has ended. Stop also ends what waits. This changes a rule that is written in the docs. Do you agree?"
- It replaces the sentence of `docs/request-for-change/rfc-computer-use-desktop-agent.md` that a second ask during a run gets 409.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63244#issuecomment-8249378193 -- the question and the owner's answer.
