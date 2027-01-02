# A profile pick made after another sign-in finished is not saved, and the sign-in that finished is kept

Summary: A company sign-in waiting at the profile picker saves its pick only while the vault's sign-in marker is the one it had at approval; when another sign-in finished meanwhile the pick stores and removes nothing, that sign-in is kept, and the sign-in ends with a 409 `signed_in_during_login`.
Decided by: Bolin Chen (@bolichen97), maintainer
Date: 2026-12-05

## Decision
A company sign-in that waits at the profile picker remembers the vault's sign-in marker when its token is approved; its pick is saved only while that marker is unchanged, so when another sign-in finished during the wait the pick stores and removes nothing, the sign-in that finished stays, and the sign-in ends with a 409 `signed_in_during_login`.

## Why
- The report shows a late pick silently replacing a sign-in that finished during the wait, and, on a switch of account, removing it. The store records when a sign-in was saved, not when it was approved; remembering the marker at approval orders the two by approval.
- Remembering it when the sign-in begins was not chosen: it refuses a sign-in approved after another one saved, which is the newer one. Remembering it at the pick never sees the sign-in in between. Writing an approval time into the marker gives the exact order but changes what the vault fingerprint reads on every save, for a difference only when two waiting tabs are both picked in.
- The trade-off owned: picking in two waiting tabs keeps the first pick and asks the second to start over.
- Waiting for the follow-up of #46133 was not chosen: keeping an approval across a retry is not planned there.
- It gives the sign-in marker of [2026-10-27-every-completed-sign-in-counts-as-an-account-change.md](2026-10-27-every-completed-sign-in-counts-as-an-account-change.md) a second job, as this wait's fence, and depends on every completed sign-in moving it; a change to that entry revisits this one. The profile step of [2026-11-23-a-company-sign-in-with-several-kiro-profiles-asks-which-one-to-use.md](2026-11-23-a-company-sign-in-with-several-kiro-profiles-asks-which-one-to-use.md) is otherwise unchanged.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/46156#issuecomment-7442447656 (the maintainer decision)
- https://github.com/kirodotdev/KiroCrew/issues/46156
- https://github.com/kirodotdev/KiroCrew/issues/46133 (the follow-up that is not planned)
