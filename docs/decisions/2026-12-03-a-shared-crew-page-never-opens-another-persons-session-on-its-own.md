# A Shared Crew chat page never opens another person's session on its own

Summary: On a Shared Crew, the chat page's own fallback to the first chat never opens a session another person started: it opens the first other session, or a new chat when there is none; a chat the person picked, a link, a stored or hinted chat, the landing after a close and a personal Crew are unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-03

## Decision

On a Shared Crew, when the chat page falls back to "the first chat" on its own (opened with no `?sid=` and no chat this browser or window remembers), it skips every session another person started and opens the first other session, or a new chat when there is none; a chat the person picks, a link, a stored or hinted chat, the landing after a close and a personal Crew are unchanged.

## Why

- A page opened with no `sid` landed in the first session of the whole Crew, whoever started it, so the next message typed there went into another person's live session without anyone picking it.
- It is the smallest change that stops that, and it reads who started a session the same way the session list's Started by filter does.
- The `/chat/<slug>` link with no `sid` is a separate change.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44943 -- the report.
- https://github.com/kirodotdev/KiroCrew/issues/44943#issuecomment-7388922621 -- the maintainer decision and its scope.
