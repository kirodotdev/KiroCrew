# The first click on a card counts once it was in sight for a second and the pointer came onto it

Summary: The first click on an approval or question card of the Ask Kiro Crew panel counts when the card was in sight, unchanged, for more than one second and the pointer came onto it after it was drawn; not when the pointer was already there or the card was replaced, changed or moved.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

The first click on an approval or question card of the Ask Kiro Crew panel counts when the card has been in sight, unchanged, for more than one second and the pointer came onto it at any time after it was drawn; it does not count when the pointer was already there, or when the card was replaced, changed its content or moved meanwhile.

## Why

- The owner's answers, 2026-12-31: "都同意" (I agree to all of them), to a numbered list that held this point: "卡片出现超过 1 秒，而且鼠标是之后才移上去的，第一次点击就算数。" (The first click counts when the card has been in sight for more than one second and the pointer came onto it after that.) Asked which of two readings of "after that" was meant, the owner chose "A": the pointer may come onto the card at any time after it was drawn.
- Before, a card took two clicks while another app was in front.
- The Send button of the text field is not part of it and stays as it was.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63179#issuecomment-8264468099 -- the point as it was put to the owner, and the answer.
- https://github.com/kirodotdev/KiroCrew/pull/63179#issuecomment-8264675762 -- the two readings, the choice, and what was told with it.
