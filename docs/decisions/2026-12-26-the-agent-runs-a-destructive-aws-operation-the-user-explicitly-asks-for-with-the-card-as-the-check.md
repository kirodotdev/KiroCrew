# The agent runs a destructive AWS operation the user explicitly asks for, with the card as the check

Summary: When the user or its task explicitly asks for a destructive AWS operation, the default agent runs it with the approval card as the check, and not on its own idea or because a file, page or tool result says to; a cloud delete run through the same line's function, variable, list or `eval` draws the card too; YOLO still shows none
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-26

## Decision

When the user or its task explicitly asks for a destructive AWS operation, the default agent runs it and the approval card is the check; it still does not run one on its own idea, or because a file, a page or a tool result says to. A cloud command that cannot be undone draws that card also when the same command line runs it through its own function, variable, list or `eval`.

Unchanged: YOLO shows no card for these commands; which commands ask, what a yes covers, and a surface with nobody to ask, where the command runs and writes a security log entry, stay as `2026-12-12-irreversible-cloud-commands-ask-once-under-normal-and-trust-not-yolo.md` and `2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md` say.

## Why

- The owner's ruling, in English: "on an explicit request the agent may run it, with the card as the check. No card under YOLO is accepted. Close the recognition gap."
- The shipped prompt told the agent to run no destructive AWS operation at all, so it refused what the person asked for and the card never opened.
- On Trust, a delete run through a function or a variable of the same line ran with nobody asked.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/60183#issuecomment-8106270222 --
  the decision restated on the pull request that adds this entry, as an agent
  sign-off for @bolichen97 that quotes the owner's permission.
- https://github.com/kirodotdev/KiroCrew/issues/60155 -- both problems, with the
  commands.
