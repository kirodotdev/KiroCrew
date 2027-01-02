# In a Shared Crew, only the Crew's owner signs the Crew in to Kiro or out of it

Summary: In a Shared Crew, starting a Kiro sign-in (Switch account included) and signing the Crew out are the machine owner's, as the profile change is; a teammate is refused, still reads the status, and has each control hidden or replaced by "Only the Crew's owner can sign this Crew in to Kiro or out of it."
Decided by: Bolin Chen (@bolichen97), maintainer
Date: 2026-12-06

## Decision
In a Shared Crew, starting a Kiro sign-in (Switch account included) and signing the Crew out are the machine owner's, as changing the Kiro profile is: a teammate with owner rights is refused with an audited `403 owner_only`, still reads the sign-in status, and every sign-in and sign-out control is hidden from them or replaced by "Only the Crew's owner can sign this Crew in to Kiro or out of it."

## Why
- Who the Crew runs as, and so which credit pool and Region every session on it uses, is the owner's choice. That is the reason `2026-12-05-a-company-sign-in-can-change-its-kiro-profile-without-signing-in-again.md` gave for holding the profile change to the host owner, and that entry left sign-in and sign-out to #47851.
- Every admitted person is still treated alike (`2026-11-01-shared-crews-give-each-person-one-role.md`): this holds one more owner choice to the machine owner, as the profile change already is, and gives no person a role.
- A teammate is never offered a sign-in that would be refused: the first-run sign-in `2026-11-13-first-run-offers-the-kiro-sign-in-with-a-skip.md` records never holds them, and the chat's sign-in prompt shows them the notice in place of Sign in.

## Evidence
- https://github.com/kirodotdev/KiroCrew/pull/48204#issuecomment-7459417787 (Bolin Chen, @bolichen97, restating the decision on the pull request that adds this entry)
- https://github.com/kirodotdev/KiroCrew/issues/47851
- https://github.com/kirodotdev/KiroCrew/pull/45403#pullrequestreview-6207103741 (the profile change held to the host owner, which left this question open)
