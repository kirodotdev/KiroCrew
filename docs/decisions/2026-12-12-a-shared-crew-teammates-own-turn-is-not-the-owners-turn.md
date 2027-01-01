# A Shared Crew teammate's own turn is not the owner's turn, also while roles are off

Summary: A turn a Shared Crew teammate sends, queues, steers, edits, regenerates or rewinds in the owner's chat is not the machine owner's turn, also while roles are off: no deny-rule override card, no YOLO or Trust answer given only on the owner's turn, no "Always allow" on a confirm card, no Approve-for-me, no crew-scoped session read and no `crew=` dispatch; the teammate keeps every route the owner gate gives them.
Decided by: Bolin Chen (@bolichen97), maintainer
Date: 2026-12-12
Supersedes: 2026-11-01-shared-crews-give-each-person-one-role.md (in part: the equal rights every admitted person keeps while roles are off do not include the owner's own rights on a turn)

## Decision
A turn a Shared Crew teammate sends, queues, steers, edits, regenerates or rewinds in the owner's chat is not the machine owner's turn, also while roles are off: it gets no deny-rule override card, no YOLO or "Trust all tools" answer that is given only on the owner's turn, no "Always allow" on a confirm card, no Approve-for-me, no crew-scoped session read and no `crew=` dispatch; the teammate keeps every route the owner gate gives them, deciding the cards of the owner's own turns included.

## Why
- The maintainer's ruling, as written on the pull request that changed the turn's owner mark: "confirm the narrowing. While roles are off, a teammate's own turns are not the owner's: they lose the owner mark, deny-rule overrides and Approve-for-me, as the 12-08 decision already does for YOLO/Trust."
- `2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md` already gives those answers only on a turn the owner sent.
- No person gets a role: every admitted person is otherwise still treated alike, and per-person rights stay with the per-person execution work.

## Evidence
- https://github.com/kirodotdev/KiroCrew/pull/47149#issuecomment-7656733240 -- the maintainer ruling.
- https://github.com/kirodotdev/KiroCrew/issues/47064 -- the report.
- https://github.com/kirodotdev/KiroCrew/issues/27006 -- the per-person execution work.
- `docs/decisions/2026-11-01-shared-crews-give-each-person-one-role.md`: the clause this narrows.
