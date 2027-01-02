# The cloud command card also shows when the shell fills in a word of the command

Summary: A dangerous cloud command shows its confirmation card (once a session under Trust, none under YOLO) also when one of its words, such as the folder or the region, is filled in by the shell first; it is the same card as for the command with that word written out, and no new kind.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2027-01-01

## Decision

A cloud command that asks a person also asks when one of its words is worked out by the shell first, as it does when that word is written out.

- It is the same card for the same commands. Who sees it, how often, and what a yes covers stay as [Trust asks once a session](2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md) says: one card for a service and session under Trust, none under YOLO.
- Only what stands in the line counts. When the filled-in word itself would be the program, the service or the word that makes the command dangerous, and the line does not say what it is, this adds no card. Where a card shows today because the line does say it, it still shows.

## Why

- The owner was asked, on 2027-01-01: "命令里有一段要先算出来时，云资源确认卡片也照样弹，可以吗？" (When a part of a command has to be worked out first, the confirmation card for cloud resources shows all the same. Is that all right?) The answer: "可以，按这个修，全绿就合并" (Yes, fix it this way, merge when everything is green.)
- Only the owner adds a card or shows one more often ([entry of 2026-12-22](2026-12-22-only-the-owner-adds-an-approval-card.md)), and a person now sees this card for commands where it was missed before.
- In 6,000 real commands that hold such a word, no new card came.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63898#issuecomment-8300288648 -- the question and the owner's answer. An agent posted this record for the owner from the owner's account and says so in it; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/pull/63898 -- the change that does this, merged on 2027-01-01 PST.
