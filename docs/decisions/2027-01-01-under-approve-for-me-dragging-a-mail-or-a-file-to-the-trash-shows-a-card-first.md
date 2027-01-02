# Under Approve for me, dragging a mail or a file to the Trash shows a card first

Summary: In every chat on Approve for me, a Computer Use drag that takes a mail or a file to the Trash (on Windows the Recycle Bin) shows an approval card before it goes out, as a press of Delete does.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2027-01-01

## Decision

In every chat on Approve for me, a Computer Use drag that takes a mail or a file to the Trash shows an approval card before it goes out, as a press of Delete does.

## Why

- The owner's words, 2027-01-01: "都同意" (I agree to all of them), to a list whose fourth point was "在“Approve for me”下，把邮件或文件拖进废纸篓前先弹卡片确认。" (under Approve for me, dragging a mail or a file to the Trash shows a card first).
- A press of Delete showed a card, and the drag that does the same did not.
- This is the owner's word that [only the owner adds an approval card](2026-12-22-only-the-owner-adds-an-approval-card.md) asks for. That entry stays as it is, and so does [the one for a press](2026-12-30-under-approve-for-me-a-button-that-sends-pays-submits-or-deletes-shows-a-card-first.md).

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8297318838 -- point 4, and the owner's answer to the points as they were put. An agent posted it for the owner, with their permission, as it says itself.
- https://github.com/kirodotdev/KiroCrew/pull/63198 -- the rule for a press, which this adds to.
