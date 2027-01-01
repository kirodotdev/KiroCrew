# Under Approve for me, a button that sends, pays, submits or deletes shows a card first

Summary: In every chat on Approve for me, a Computer Use press that sends, pays, submits, deletes or the like shows an approval card once before it is pressed, also when Kiro Agent finds the step safe and also when the person asked for it in words.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30

## Decision

In every chat on Approve for me, a Computer Use press that sends, pays, submits, deletes or the like shows an approval card once before it is pressed, also when Kiro Agent finds the step safe and also when the person asked for it in words.

## Why

- The owner's words, 2026-12-30: "都要" (yes to all of them), to a list whose second point was "发送、付款、提交、删除这类按钮，先弹一次卡片。" (a button that sends, pays, submits or deletes shows a card once first).
- In a measurement with the real engine, 20 of 20 such clicks ran without a card outside rate limits.
- Told with it: one message can take one to three cards, and a button with a rare name is still missed.
- This is the owner's word that [only the owner adds an approval card](2026-12-22-only-the-owner-adds-an-approval-card.md) asks for. That entry stays as it is.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63179#issuecomment-8243846674 -- the owner's answer and what was told with it.
