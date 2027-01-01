# A company sign-in can change its Kiro profile from Settings > Kiro account without signing in again

Summary: A stored company (IAM Identity Center) sign-in that lists two or more Kiro profiles can change its profile from Settings > Kiro account without signing in again, through a "Change Kiro profile" text button under the profile's Region line, host owner only: a Shared Crew teammate with owner rights is refused; no change is offered for a profile an edition pins or on an LTS build, and `kirocrew kas login` stays as it is (supersedes, in part, 2026-11-23-a-company-sign-in-with-several-kiro-profiles-asks-which-one-to-use.md: a picker after sign-in was "not chosen").
Decided by: Joe Guo (maintainer, @iamwhatever); held to the host owner by Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-05
Supersedes: 2026-11-23-a-company-sign-in-with-several-kiro-profiles-asks-which-one-to-use.md (in part: "A picker in the Kiro Account modal after sign-in was not chosen", the "not chosen" part only)

## Decision

A stored company (IAM Identity Center) sign-in that lists two or more Kiro
profiles can change its profile from Settings > Kiro account without signing in
again, through a "Change Kiro profile" text button under the profile's Region
line, host owner only: a Shared Crew teammate with owner rights is refused; no
change is offered for a profile an edition pins or on an LTS build, and
`kirocrew kas login` stays as it is.

## Why

- The profiles are listed with the stored sign-in's own token, and the pick is
  stored by the sign-in's existing poll and its own save step, which gains one
  store write that changes only the profile ARN; so there is one new list
  route, no write route, and no way to change the stored profile outside the
  sign-in's own save.
- This replaces the "not chosen" part of the entry this one supersedes, which
  turned a picker after sign-in down for needing a list route, a write route
  and a second way to change the stored profile outside the sign-in's own
  save; the rest of that entry is unchanged.
- Host owner only: a profile change moves the Crew to another credit pool and
  possibly another Region, so only the host owner (the machine owner) may list
  the profiles and store a pick. A Shared Crew teammate with owner rights gets
  an audited refusal on both, nothing changes, and their card offers no
  control.
- Sign-in and sign-out keep the owner gate they have; whether that gate should
  be held to the machine owner too is not decided here.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/45403#issuecomment-7429843783 (the maintainer decision, restated on the pull request that adds this entry)
- https://github.com/kirodotdev/KiroCrew/issues/45348#issuecomment-7429505973 (its first statement, on the issue; the comment above corrects the control's label and names the one store write)
- https://github.com/kirodotdev/KiroCrew/issues/45348
- https://github.com/kirodotdev/KiroCrew/pull/45403 (the change this decision allows)
- https://github.com/kirodotdev/KiroCrew/pull/45403#pullrequestreview-6207103741 (the maintainer who made the 2026-11-23 decision agrees to replace its "not chosen" part and holds the change to the host owner)
- https://github.com/kirodotdev/KiroCrew/issues/47851 (the open question of who may use the sign-in and sign-out routes in a Shared Crew)
