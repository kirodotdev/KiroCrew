# A Bot's name, description and goal text keep a newer emoji, as its conversation starters do

Summary: A Bot's display name, description, and goal and key-result text keep an emoji newer than the gateway's Unicode table (an unassigned code point of U+1F000..U+1FAFF), as its conversation starters do; every other removal and the credential checks stay, and the Bot's own name, description and reading saves name each control character, joiner or bidi control removed.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

A Bot's display name, description, and goal and key-result text keep an emoji
newer than the gateway's Unicode table (a code point of U+1F000..U+1FAFF the
table leaves unassigned), as its conversation starters do; every other
character these fields lose still goes, the credential checks and masking are
unchanged, and when a Bot changes its own name or description or records a
key-result reading, the answer names each control character, joiner or bidi
control removed, by its code point.

## Why

- An emoji added since the gateway's Unicode version vanished from these fields
  with no word, while a conversation starter keeps it.
- The review of the starter change asked for the newer emoji to be kept rather
  than reported, and one rule for every Bot label is easier to predict.
- The crew editor already stores such code points in a display name and a
  description as typed, and nothing cleans them again on load.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52352#issuecomment-7738359630 --
  the maintainer's decision and its scope.
- https://github.com/kirodotdev/KiroCrew/issues/52352 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/52870#issuecomment-7712261739 --
  the review that asked conversation starters to keep a newer emoji.
- https://github.com/kirodotdev/KiroCrew/pull/52870 -- the starter rule this
  extends.
