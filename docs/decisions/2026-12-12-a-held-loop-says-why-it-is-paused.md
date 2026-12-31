# A held loop says why it is paused

Summary: A goal loop held stopped because its saved record does not match the gateway's own last save (`unverified_row`) says so in its goal popover's paused line and in a Bot's patrol row, each asking the person to check it before pressing Play or Resume; the hold and the arm tools' refusal while it lasts are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

A goal loop the gateway loaded stopped because its saved record does not
match the gateway's own last save (`unverified_row`) says so where its owner
reads why a loop stopped: the goal popover's paused line, which tells the
person to check the goal before pressing Play, and a Bot's "Watching its
tasks" patrol row, which tells them to check it before Resume. The hold
itself and the arm tools' refusal while it lasts are unchanged.

## Why

- The popover and the patrol row already name why a loop stopped for the other
  stop reasons, but a held loop read only "Paused" or "Stopped", so the
  person could not tell it was held for them to review.
- The arm tools refuse such a loop in the agent's own turn, so the chat shows
  no "Automation loop NOT armed" notice for it; these two lines are where the
  person sees the hold.
- The hold keeps a record that was changed outside the gateway from running
  until its owner has looked at it, so each line asks for that look rather
  than only offering Play or Resume.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/51146#issuecomment-7642517720 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/51146 -- the report.
- https://github.com/kirodotdev/KiroCrew/pull/51294 -- the arm tools' refusal and
  the stop record's explanation for a held loop.
