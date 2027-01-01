# The model chip names a model the agent set and marks it as set by the agent

Summary: When a chat has no model of its own and runs on the model its agent sets, the composer's model chip names that model and marks it as set by the agent; display only, the Default Model does not override an agent's own model.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

When a chat has no model picked for it and runs on the model its agent sets (the agent file's `model`, or a model set for that agent or Bot in Settings), the composer's model chip names that model and marks it as set by the agent; this is display only, the Default Model does not override an agent's own model, and a model picked in the chat's own picker still comes before the agent's.

## Why

- The reporter's chat ran on the agent file's model while they believed the Default Model they had chosen was in use, and nothing on the chip said otherwise.
- Changing only what is shown makes the mismatch visible without changing which model anyone's chats run on or are billed for.
- The model chip stays the one model control; the mark is on it, not a second control.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43219#issuecomment-7295214994 -- the ruling.
- https://github.com/kirodotdev/KiroCrew/issues/43219 -- the report.
