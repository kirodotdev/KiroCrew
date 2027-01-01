# An app that is already open comes to the front when the person asks to open it

Summary: When the person asks to open an app and it is open already, it is brought to the front; for this one case it replaces the rule that the foreground is never taken.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

When the person asks to open an app and it is open already, it is brought to the front.

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a numbered list in which each point had a recommendation. The point was: "说"打开计算器"时它已经开着，就把它带到最前面。" (When you say "open the calculator" and it is open already, it is brought to the front.)
- The owner was told what it changes: the rule until then was that the foreground is never taken. For this one case it replaces the line of `docs/request-for-change/rfc-computer-use-background-operation.md` that a launch never asks for the person's foreground, and the line of `docs/request-for-change/rfc-computer-use-other-space.md` that nothing there activates an app.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63161#issuecomment-8264468591 -- the point and the owner's answer.
