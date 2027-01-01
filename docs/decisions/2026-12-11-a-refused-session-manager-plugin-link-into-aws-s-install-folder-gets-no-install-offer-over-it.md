# A refused Session Manager plugin link into AWS's install folder is the copy reported and gets no offer to install AWS's package over it

Summary: When the provenance check refuses `/usr/local/bin/session-manager-plugin` and it links into AWS's install folder, it is the copy reported unless another refused copy has the `chown` fix, every other path the check refuses is named with its reason, and `kirocrew cloud connect` and `kirocrew cloud launch` offer no install of AWS's package over it, whatever the reason and also when it is the only refused copy.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-11

## Decision

When the provenance check refuses `/usr/local/bin/session-manager-plugin` and that
link points into AWS's install folder (`/usr/local/sessionmanagerplugin`), it is the
copy reported unless another refused copy has the `chown` fix, the other paths the
check refuses are named with their reasons, and `kirocrew cloud connect` and
`kirocrew cloud launch` do not offer to install AWS's package over that link,
whatever the reason and also when it is the only refused copy.

## Why

- That link is the one Kiro Crew's install and AWS's Linux packages create, so the
  install puts it back in the same folder, and the offer is not a step that clears
  the refusal. A refused copy in another folder, such as
  a link in `/opt/homebrew/bin`, can still be passed over by a new install, and
  keeps the offer.
- With two refused copies, the message named only the first one found, which can be
  a copy in another account's Homebrew folder, while the link an install of AWS's
  package writes went unnamed.
- What the check accepts or refuses, and the step given for each refusal, stay as
  they were. This decision covers only an install of AWS's package over that link;
  it does not decide whether Kiro Crew may install a copy of its own elsewhere.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46311#issuecomment-7635384458 --
  the maintainer decision on record on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/46311 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/50509 -- part 1 of the issue, which
  withheld the offer for a world-writable copy in AWS's install folder.
- https://github.com/kirodotdev/KiroCrew/pull/50432 -- the pull request that names
  every refused file and folder on the way to the reported copy.
