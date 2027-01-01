# A dashboard chat in YOLO or "Trust all tools" does not ask the person to confirm a step in prose

Summary: Superseded by the 2026-12-27 entry on YOLO and approval cards. While YOLO or "Trust all tools" answers a dashboard chat's tool approvals, each turn a person sends tells the model not to ask in prose to confirm a step (deletes, sends and pushes included) but to do it and report; a step needing a sign-in, credential or permission only the person holds is reported as blocked; the note is gone on the first turn after the mode is off, and cron runs, loop wakes and sub-agents never get it. Only what the model is told changes.
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-09

## Decision
While YOLO or "Trust all tools" answers a dashboard chat's tool approvals, the model is told on each turn a person sends not to ask in prose to confirm or approve a step, deletes, sends and pushes included, but to do it and report what it did; a step that needs a sign-in, credential or permission only the person holds is reported as blocked, and the note is gone on the first turn after the mode is turned off.

## Why
It is part of the same team decision that lets these grants answer override cards and confirm-only asks: a person who chose YOLO or "Trust all tools" chose not to be stopped, and a question in prose stops a long run the same way a card does. Only what the model is told changes. Denied commands, the cards that stay with a person under every grant, the sandbox and the credential masks decide as before, and cron runs, loop wakes and sub-agents never get the note.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/49727#issuecomment-7542337388 (this ruling)
- https://github.com/kirodotdev/KiroCrew/issues/49727#issuecomment-7534418514 (the team decision it is part of)
