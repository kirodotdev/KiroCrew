# A bare Escape in the message box closes the open chat side panel

Summary: With the chat side panel open, a bare Escape in the main chat's message box closes it as the last thing that Escape does: an open picker, menu, dialog, file preview or chat search, a dictation, a prompt optimize, voice read-back, IME composition and the welcome screen's previous-chat suggestions take that Escape first, and the next press closes the panel; a notification card stays open on the press that closes it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

With the chat side panel open, a bare Escape in the main chat's message box
closes the panel, as the last thing that Escape does: an open picker, menu,
dialog, file preview or chat search, a dictation, a prompt optimize, voice
read-back, IME composition and the welcome screen's previous-chat suggestions
each take that Escape first, and the next press closes the panel; a
notification card that answers only an unclaimed Escape stays open on the press
that closes the panel.

## Why

- The request: with the side panel open, Escape in the message box should
  close it; until now Escape closed the panel only from inside one of its views.
- One press does one thing, so the panel close runs only after everything the
  message box's Escape already gives way to.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/42254 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/42254#issuecomment-7384253068 --
  the maintainer's ruling.
