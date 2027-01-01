# Only the owner adds an approval card

Summary: Only the owner (@bolichen97) decides that a call shows a new approval card, that a card shows more often, or that a kind of turn, a new one included, does not take the chat's Trust or YOLO; it needs an entry that quotes the owner and links their comment, and a new kind of session or turn follows the 2026-12-21 table from its first version.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22

## Decision

Only the owner (@bolichen97) decides that a call shows an approval card it did not show before, that a card shows more often, or that a kind of turn does not take the chat's Trust or YOLO, a new kind of session or background turn included: such a change needs a new entry here that quotes the owner's words and links the comment they are in, and the entry says which calls ask, in which mode and how often. A pull request that adds a kind of session or turn follows the [2026-12-21 table](2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md) from its first version and adds that kind's rows to `test/test_trust_yolo_rule_table.py` or `test/test_trust_yolo_rule_table_children.py`. A safety argument, a review finding or a default is not the owner's decision. Fewer cards within the table need no entry.

## Why

- The owner's words, 2026-12-22: "将来不准随便改弹窗规则 用户很烦频繁弹窗" (from now on nobody may change the approval-card rules at will; users are fed up with frequent cards).
- Each card was added by a change that was reasonable alone. Together they stopped chats on Trust and YOLO in background turns, workers and Bots, where nobody was there to answer.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7973124340 -- the owner's ruling, restated on the pull request that adds this entry.
- `docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md` -- the table this protects.
